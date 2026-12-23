"""Themes of the TUI: one table of styles per theme (``theme = "dark" | "light" | "mono"``).

Calm by design: text in the terminal's own colour, one accent (the KIste red), dim grey for
secondary information, colour only where it carries meaning (diff, test state, permission mode).
"""
from __future__ import annotations

THEMES = ('dark', 'light', 'mono')

_DARK = {
    'accent': '#d75f5f', 'dim': '#767676', 'faint': '#585858', 'text': '', 'strong': 'bold',
    'ok': '#87af87', 'warn': '#d7af5f', 'bad': '#ff6f6f', 'info': '#87afd7', 'plan': '#af87d7',
    'code': '#d7d7af', 'code-bg': 'bg:#262626', 'bar': 'bg:#1c1c1c', 'sel': 'reverse',
    'add': '#87d787', 'del': '#ff7f7f', 'hunk': '#5fafd7',
}
_LIGHT = {
    'accent': '#af0000', 'dim': '#6c6c6c', 'faint': '#a8a8a8', 'text': '', 'strong': 'bold',
    'ok': '#008700', 'warn': '#875f00', 'bad': '#d70000', 'info': '#005faf', 'plan': '#5f00af',
    'code': '#5f5f00', 'code-bg': 'bg:#eeeeee', 'bar': 'bg:#e4e4e4', 'sel': 'reverse',
    'add': '#008700', 'del': '#d70000', 'hunk': '#005f87',
}


def styles(theme: str = 'dark') -> dict[str, str]:
    """prompt_toolkit class -> style for ``theme`` (unknown names fall back to dark)."""
    if theme == 'mono':
        c = {k: '' for k in _DARK}
        c.update(strong='bold', dim='', faint='', sel='reverse', bar='reverse', accent='bold', bad='bold',
                 warn='bold', code='italic')
    else:
        c = _LIGHT if theme == 'light' else _DARK
    bar = c['bar']
    return {
        # frame
        'header': f'{bar}', 'header-brand': f'{bar} {c["accent"]} bold', 'header-key': f'{bar} {c["dim"]}',
        'header-value': f'{bar}', 'header-warn': f'{bar} {c["warn"]} bold', 'header-bad': f'{bar} {c["bad"]} bold',
        'ctx-used': f'{bar} {c["ok"]}', 'ctx-high': f'{bar} {c["warn"]}', 'ctx-free': f'{bar} {c["faint"]}',
        'footer': c['dim'], 'footer-key': c['strong'], 'status': c['dim'], 'status-busy': c['info'],
        'rule': c['faint'], 'prompt': f'{c["accent"]} bold',
        'mode-ask': f'{c["info"]} bold', 'mode-auto': f'{c["ok"]} bold', 'mode-plan': f'{c["plan"]} bold',
        'mode-all': f'{c["bad"]} bold',
        # conversation
        'user-label': f'{c["accent"]} bold', 'user': 'bold', 'kcode-label': c['text'] or '', 'assistant': '',
        'md-heading': 'bold underline' if not c['strong'] else 'bold', 'md-bold': 'bold', 'md-italic': 'italic', 'md-code': c['code'],
        'md-block': f'{c["code"]} {c["code-bg"]}', 'md-bullet': c['accent'], 'md-quote': f'{c["dim"]} italic',
        'reasoning-head': f'{c["dim"]} italic', 'reasoning': c['dim'],
        'tool': c['info'], 'tool-dot': c['ok'], 'tool-dot-run': c['warn'], 'tool-error': f'{c["bad"]} bold',
        'tool-args': c['text'], 'tool-note': c['dim'], 'tool-ok': c['ok'], 'tool-bad': c['bad'],
        'tool-output': c['dim'], 'tool-more': f'{c["faint"]} italic', 'tool-gutter': c['faint'],
        'diff-add': c['add'], 'diff-del': c['del'], 'diff-hunk': c['hunk'], 'diff-file': 'bold',
        'info': c['dim'], 'warn': c['warn'], 'error': f'{c["bad"]} bold',
        'report-head': f'{c["accent"]} bold', 'report-ok': f'{c["ok"]} bold', 'report-open': f'{c["warn"]} bold',
        'report-bad': f'{c["bad"]} bold', 'report': '',
        'viewer-title': f'{c["sel"]} bold', 'viewer': '',
        # dialogs
        'panel-border': c['accent'] or 'bold', 'panel-title': f'{c["accent"]} bold', 'panel-body': '', 'panel-choice': '',
        'panel-selected': c['sel'], 'panel-hint': c['dim'],
    }


MODE_BADGE = {'ask': ('mode-ask', '? Ask'), 'auto': ('mode-auto', '⏵ Auto-edit'),
              'plan': ('mode-plan', '⏸ Plan'), 'all': ('mode-all', '⏵⏵ Allow all')}
