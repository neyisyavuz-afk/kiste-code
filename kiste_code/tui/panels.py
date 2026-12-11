"""Bordered overlay panels (approval, pickers, confirmations) as prompt_toolkit fragments.

Taken over from Hermes-Agent (MIT, © 2025 Nous Research): ``hermes_cli/cli_panel.py`` (``_Panel``),
``hermes_cli/cli_render.py`` (``_panel_box_width``, ``_wrap_panel_text``, panel line helpers),
``hermes_cli/cli_tui_wrap.py`` (``_prefix_wrapped_rows``), the viewport rule of
``hermes_cli/cli_model_switch_mixin.py`` (``_compute_model_picker_viewport``) and the layout rules of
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
    parts = text.expandtabs(4).splitlines() or ['']
    wrapped = [row for part in parts
               for row in (textwrap.wrap(part, width=max(8, width), subsequent_indent=subsequent_indent, **kw) or [''])]
    return wrapped or ['']


def prefix_wrapped_rows(label: str, width: int, first_prefix: str, indent: str) -> list[str]:
    """Wrap first, then prefix (the cursor cell never costs the label its width)."""
    rows = wrap_panel_text(label, width)
    return [(first_prefix if i == 0 else indent) + row for i, row in enumerate(rows)]


def picker_viewport(selected: int, scroll_offset: int, n: int, term_rows: int, reserved: int = 8,
                    chrome: int = 6, min_visible: int = 3) -> tuple[int, int]:
    """(scroll_offset, visible) so ``selected`` stays on screen."""
    max_visible = max(min_visible, term_rows - reserved - chrome)
    if n <= max_visible:
        return 0, n
    if selected < scroll_offset:
        scroll_offset = selected
    elif selected >= scroll_offset + max_visible:
        scroll_offset = selected - max_visible + 1
    return max(0, min(scroll_offset, n - max_visible)), max_visible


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
                 term_cols: int, term_rows: int, style: str = 'panel') -> list:
    """Title, body (cut first when space is short), a scrolling choice list and a hint row."""
    box = panel_box_width(title, body[:12] + labels + [hint], term_cols)
    inner = max(8, box - 2)
    body_rows = [w for line in body for w in wrap_panel_text(line, inner, keep_ws=True)]
    budget = max(4, term_rows - 7)  # header, status, rule, input, footer stay visible
    keep = max(2, budget // 3)
    if len(body_rows) > keep and state.get('keep_tail'):  # a log tail: the head line and the last lines stay
        body_rows = body_rows[:1] + ['… (shortened, full text in the transcript)'] + body_rows[-max(1, keep - 2):]
    elif len(body_rows) > keep:  # the end of the body is cut first (keep the command on top)
        body_rows = body_rows[:max(1, budget // 3 - 1)] + ['… (shortened)']
    wrapped = [prefix_wrapped_rows(label, inner - 5, '', '') for label in labels]
    offset, visible = picker_viewport(selected, state.get('_scroll', 0), len(labels), term_rows)
    while visible > 1 and len(body_rows) + 4 + sum(len(w) for w in wrapped[offset:offset + visible]) > budget:
        visible -= 1
        if selected >= offset + visible:
            offset = selected - visible + 1
    state['_scroll'] = offset
    choice_rows = []
    for i in range(offset, min(offset + visible, len(labels))):
        lead = f'❯ {num_prefix(i)}. ' if i == selected else f'  {num_prefix(i)}. '
        for row in prefix_wrapped_rows(labels[i], inner - len(lead), lead, ' ' * len(lead)):
            choice_rows.append((i, row))
    if offset + visible < len(labels):
        hint = f'{hint} · ↓ {len(labels) - offset - visible} more'
    panel = Panel(f'class:{style}-border', box, title, f'class:{style}-title')
    for row in body_rows:
        panel.row(f'class:{style}-body', row)
    if body_rows:
        panel.blank()
    for i, row in choice_rows:
        panel.row(f'class:{style}-selected' if i == selected else f'class:{style}-choice', row)
    panel.blank()
    panel.row(f'class:{style}-hint', hint)
    return panel.close()
