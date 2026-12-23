"""Bordered overlay panels (approval, pickers, confirmations) as prompt_toolkit fragments.

Taken over from Hermes-Agent (MIT, © 2025 Nous Research): ``hermes_cli/cli_panel.py`` (``_Panel``),
``hermes_cli/cli_render.py`` (``_panel_box_width``, ``_wrap_panel_text``, panel line helpers),
``hermes_cli/cli_tui_wrap.py`` (``_prefix_wrapped_rows``) and the layout rules of
``hermes_cli/cli_tui_mixin.py`` (approval panel: title, command and choices always render, the
description is cut first; scroll list panel with ``❯`` cursor and 1–9 quick-select labels).
Reduced to what kcode needs: no skins, no i18n catalog, the terminal size comes from the app.
"""
from __future__ import annotations

import textwrap


def num_prefix(i: int) -> str:
    """Quick-select key label: 1-9 for items 1-9, 0 for the 10th, blank beyond."""
    return str(i + 1) if i < 9 else ('0' if i == 9 else ' ')


def panel_box_width(title: str, content_lines: list[str], term_cols: int, min_width: int = 46,
                    max_width: int = 96) -> int:
    """Stable panel width wide enough for the title and content (incl. borders)."""
    longest = max([len(title)] + [len(line) for line in content_lines] + [min_width - 4])
    inner = min(max(longest + 4, min_width - 2), max_width - 2, max(24, term_cols - 6))
    return inner + 2


def wrap_panel_text(text: str, width: int, subsequent_indent: str = '', *, keep_ws: bool = False) -> list[str]:
    """Each source line wraps on its own: a newline inside a row would break the right border."""
    kw = (dict(replace_whitespace=False, drop_whitespace=False) if keep_ws
          else dict(break_long_words=True, break_on_hyphens=False))
    out: list[str] = []
    for part in text.expandtabs(4).splitlines() or ['']:
        rows = textwrap.wrap(part, width=max(8, width), subsequent_indent=subsequent_indent, **kw) or ['']
        out += rows[:1] + [row[1:] if keep_ws and row.startswith(' ') else row for row in rows[1:]]  # the blank of the break
    return out


def prefix_wrapped_rows(label: str, width: int, first_prefix: str, indent: str) -> list[str]:
    """Wrap first, then prefix (the cursor cell never costs the label its width)."""
    rows = wrap_panel_text(label, width)
    return [(first_prefix if i == 0 else indent) + row for i, row in enumerate(rows)]


def picker_viewport(selected: int, scroll_offset: int, heights: list[int], room: int) -> tuple[int, int]:
    """(scroll_offset, visible): the choices that fit into ``room`` rows, with ``selected`` among them."""
    offset = min(scroll_offset, selected)
    while offset < selected and sum(heights[offset:selected + 1]) > room:
        offset += 1
    while offset > 0 and sum(heights[offset - 1:]) <= room:  # no empty rows below the last choice
        offset -= 1
    visible = 1
    while offset + visible < len(heights) and sum(heights[offset:offset + visible + 1]) <= room:
        visible += 1
    return offset, visible


class Panel:
    """Fragment accumulator for one bordered panel (``(style, text)`` tuples)."""

    def __init__(self, border: str, box_width: int, title: str = '', title_style: str = ''):
        self.lines: list = []
        self.border, self.width = border, box_width
        if title:
            self.lines += [(border, '╭─ '), (title_style, title),
                           (border, ' ' + '─' * max(0, box_width - len(title) - 3) + '╮\n')]
        else:
            self.lines.append((border, '╭' + '─' * box_width + '╮\n'))

    def row(self, style: str, text: str) -> None:
        self.lines += [(self.border, '│ '), (style, text.ljust(max(0, self.width - 2))[:max(0, self.width - 2)]),
                       (self.border, ' │\n')]

    def blank(self) -> None:
        self.lines.append((self.border, '│' + ' ' * self.width + '│\n'))

    def close(self) -> list:
        self.lines.append((self.border, '╰' + '─' * self.width + '╯'))
        return self.lines


def choice_panel(title: str, body: list[str], labels: list[str], selected: int, hint: str, state: dict,
                 term_cols: int, max_rows: int, style: str = 'panel') -> list:
    """Title, body, a scrolling choice list and the hint, in at most ``max_rows`` rows (more only when not even one
    choice fits). The body is cut first when space is short: the number of missing lines and its last line stay
    visible, ``state['full']`` says where all of it is, and the first ``state['head']`` entries are not cut."""
    box = panel_box_width(title, body[:12] + labels + [hint], term_cols)
    inner = max(8, box - 2)
    count = state.get('head', 0)
    head, body_rows = ([w for line in part for w in wrap_panel_text(line, inner, keep_ws=True)] for part in (body[:count], body[count:]))
    leads = [f'  {num_prefix(i)}. ' for i in range(len(labels))]
    choices = [prefix_wrapped_rows(label, inner - len(lead), lead, ' ' * len(lead)) for lead, label in zip(leads, labels)]
    heights = [len(rows) for rows in choices]
    hint_rows = wrap_panel_text(hint, inner)
    if sum(heights) > max_rows - 5:  # the choices may scroll: the hint says how many are left
        hint_rows = wrap_panel_text(f'{hint} · ↓ {len(labels)} more', inner)
    room = max_rows - 4 - len(hint_rows)  # the borders and the two blank rows
    keep = max(3, max(room - sum(heights), room // 3) - len(head))

    def cut(rows: list[str], keep: int, first: int) -> list[str]:
        """At most ``keep`` rows: ``first`` ones, how many are missing, the last ones."""
        if len(rows) <= keep:
            return rows
        note = lambda n: wrap_panel_text(f'… {n} more lines{", " + state["full"] if state.get("full") else ""}', inner)
        shown = max(2, keep - len(note(len(rows))))
        first = min(first, shown - 1)
        return rows[:first] + note(len(rows) - shown) + rows[first - shown:]
    if len(body_rows) > keep:  # blank lines go first
        body_rows = [row for row in body_rows if row.strip()]
    # The start of a command and its last line stay; of a log the line on top and its last lines.
    body_rows = cut(body_rows, keep, 1 if state.get('keep_tail') else keep)
    body_rows = cut(head, max(3, room - 1 - len(body_rows)), len(head)) + body_rows  # cut only when the window is too small
    offset, visible = picker_viewport(selected, state.get('_scroll', 0), heights, max(1, room - len(body_rows)))
    state['_scroll'] = offset
    below = len(labels) - offset - visible
    hint_rows = wrap_panel_text(f'{hint} · ↓ {below} more' if below else hint, inner)
    panel = Panel(f'class:{style}-border', box, title, f'class:{style}-title')
    roomy = 4 + len(body_rows) + sum(heights[offset:offset + visible]) + len(hint_rows) <= max_rows  # else without blank rows
    for row in body_rows:
        panel.row(f'class:{style}-body', row)
    if body_rows and roomy:
        panel.blank()
    for i in range(offset, offset + visible):
        for n, row in enumerate(choices[i]):
            mark = '❯' + row[1:] if i == selected and n == 0 else row
            panel.row(f'class:{style}-selected' if i == selected else f'class:{style}-choice', mark)
    if roomy:
        panel.blank()
    for row in hint_rows:
        panel.row(f'class:{style}-hint', row)
    return panel.close()
