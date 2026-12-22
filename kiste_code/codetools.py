"""Coding tools beyond read/edit: glob, multi_edit, apply_patch, outline, diagnostics, git history.

Same rules as ``tools.py``: paged results that name the next call, refusals that name the value
received and what is allowed, file access only inside the repository. Everything here is
standard library plus whatever checker the machine already has (ruff, pyright, mypy, eslint, tsc,
cargo, go, shellcheck, ctags) – detected per call, never installed.
"""
from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .storage import page_lines
from .tools import (FileState, Mutation, ToolContext, ToolError, _coerce_arg, _decode_text, _diff, _lf, _note_syntax, _read_text,
                    apply_edit, changed_files, commit, edit_facts, edit_state, file_state, git, join_eol, split_eol,
                    syntax_problem)

GLOB_LIMIT = 200


# ---- glob --------------------------------------------------------------------------------------
def glob_regex(pattern: str) -> re.Pattern:
    """Glob with ``**`` (any depth), ``*``/``?`` (inside one path part) and ``[...]`` classes."""
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith('**/', i):
            out.append('(?:.*/)?')
            i += 3
            continue
        if pattern.startswith('**', i):
            out.append('.*')
            i += 2
            continue
        if c == '*':
            out.append('[^/]*')
        elif c == '?':
            out.append('[^/]')
        elif c == '[':
            j = pattern.find(']', i + 1)
            if j < 0:
                out.append(re.escape(c))
            else:
                body = pattern[i + 1:j]
                out.append('[' + ('^' + body[1:] if body.startswith('!') else body) + ']')
                i = j
        elif c == '{':
            j = pattern.find('}', i + 1)
            if j < 0:
                out.append(re.escape(c))
            else:
                out.append('(?:' + '|'.join(re.escape(p) for p in pattern[i + 1:j].split(',')) + ')')
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile(''.join(out) + r'\Z')


def repo_files(ctx: ToolContext, include_ignored: bool = False) -> list[str]:
    """Tracked + untracked files (``.gitignore`` respected unless ``include_ignored``)."""
    args = ['ls-files', '-z', '--cached', '--others']
    if not include_ignored:
        args.append('--exclude-standard')
    proc = git(ctx.ws, *args)
    files = sorted({p for p in proc.stdout.split('\0') if p and (ctx.ws.repo / p).is_file()})
    return files


def t_glob(ctx: ToolContext, a: dict) -> str:
    pattern = a.get('pattern', '**/*').strip() or '**/*'
    root = ctx.ws.resolve(a.get('path', '.'), must_exist=True)
    base = ctx.ws.rel(root)
    prefix = '' if base == '.' else base.rstrip('/') + '/'
    rx = glob_regex(pattern)
    by_name = '/' not in pattern
    hits = []
    for rel in repo_files(ctx, bool(a.get('include_ignored'))):
        if prefix and not rel.startswith(prefix):
            continue
        sub = rel[len(prefix):]
        if rx.match(sub.rsplit('/', 1)[-1] if by_name else sub):
            hits.append(rel)
    if a.get('sort') == 'mtime':
        hits.sort(key=lambda r: (ctx.ws.repo / r).stat().st_mtime, reverse=True)
    total = len(hits)
    if not total:
        return (f'No files for pattern={pattern!r} under {base} (.gitignore respected'
                + ('' if a.get('include_ignored') else '; include_ignored=true shows ignored ones') + ')')
    offset, limit = a.get('offset', 1), a.get('limit', GLOB_LIMIT)
    if offset > total:
        raise ToolError(f'glob: offset got {offset}; allowed: 1–{total}')
    page = hits[offset - 1: offset - 1 + limit]
    more = total - (offset - 1 + len(page))
    from .tools import _call
    nxt = _call('glob', a, ('pattern', 'path', 'sort', 'include_ignored', 'limit'), offset=offset + len(page))
    tail = f'\n… {more} more: {nxt}' if more > 0 else ''
    return f'Files {offset}–{offset + len(page) - 1} of {total}:\n' + '\n'.join(page) + tail


# ---- multi_edit --------------------------------------------------------------------------------
def t_multi_edit(ctx: ToolContext, a: dict) -> str:
    full = ctx.ws.resolve(a['path'], must_exist=True)
    rel = ctx.ws.rel(full)
    original = edit_state(full, rel)
    raw = _decode_text(original.data, rel)
    content, crlf = split_eol(raw)
    edits = a['edits']
    if not edits:
        raise ToolError('multi_edit: edits got []; allowed: list of {old_string, new_string[, replace_all]}')
    updated, notes = content, []
    for n, edit in enumerate(edits, 1):
        if not isinstance(edit, dict) or 'old_string' not in edit or 'new_string' not in edit:
            raise ToolError(f'multi_edit: entry {n} got {edit!r}; allowed: {{old_string, new_string, '
                            'replace_all?}} – nothing changed')
        label = f'multi_edit entry {n}'
        old = _coerce_arg(label, 'old_string', edit['old_string'], {'type': 'string'})
        new = _coerce_arg(label, 'new_string', edit['new_string'], {'type': 'string'})
        every = _coerce_arg(label, 'replace_all', edit.get('replace_all', False), {'type': 'boolean'})
        try:
            updated, note = apply_edit(updated, _lf(old), _lf(new), every, rel, tool=label)
        except ToolError as err:
            raise ToolError(f'{err} – none of the {len(edits)} edits written (all or nothing).') from None
        if note:
            notes.append(f'entry {n}{note}')
    if updated == content:
        return f'{rel} unchanged ({len(edits)} entries without effect).'
    sent = sum(len(str(e.get('old_string', ''))) + len(str(e.get('new_string', ''))) for e in edits)
    after = FileState(join_eol(updated, crlf).encode(), original.mode)
    changes = commit(ctx, 'multi_edit', [Mutation(full, rel, original, after, sent)])
    extra = ('\n' + '; '.join(notes)) if notes else ''
    return (f'{rel} changed ({len(edits)} edits).{extra}{_note_syntax(full, content)}'
            f'{edit_facts(ctx, rel, content, updated)}\n{_diff(rel, content, updated)}{changes.warning}')


# ---- apply_patch (unified diff, tolerant to wrong line numbers) --------------------------------
@dataclass
class Hunk:
    start: int  # old start line from the header (a hint only)
    lines: list = field(default_factory=list)  # (' '|'-'|'+', text)
    no_eol_old: bool = False  # "\\ No newline at end of file" after the old side's last line
    no_eol_new: bool = False  # ... after the new side's last line


_GIT_HEADER = ('diff ', 'index ', 'new file mode', 'deleted file mode', 'similarity index', 'dissimilarity index',
               'rename from', 'rename to', 'copy from', 'copy to', 'old mode', 'new mode', 'Binary files')


@dataclass
class FilePatch:
    old: Optional[str]
    new: Optional[str]
    hunks: list = field(default_factory=list)


def _strip_prefix(path: str) -> Optional[str]:
    path = path.split('\t', 1)[0].strip()
    if path == '/dev/null':
        return None
    if path.startswith(('a/', 'b/')):
        path = path[2:]
    return path


def parse_unified(text: str) -> list[FilePatch]:
    patches: list[FilePatch] = []
    lines = text.splitlines()
    while lines and lines[0].strip().startswith('```'):  # a patch wrapped in a Markdown fence
        lines.pop(0)
    while lines and (lines[-1].strip().startswith('```') or not lines[-1].strip()):
        lines.pop()
    i = 0
    current: Optional[FilePatch] = None
    while i < len(lines):
        line = lines[i]
        if line.startswith('--- ') and i + 1 < len(lines) and lines[i + 1].startswith('+++ '):
            current = FilePatch(_strip_prefix(line[4:]), _strip_prefix(lines[i + 1][4:]))
            patches.append(current)
            i += 2
            continue
        if (line.startswith('rename from ') and i + 1 < len(lines) and lines[i + 1].startswith('rename to ')
                and not (i + 2 < len(lines) and lines[i + 2].startswith('--- '))):
            patches.append(FilePatch(line.removeprefix('rename from '), lines[i + 1].removeprefix('rename to ')))
            i += 2
            continue
        m = re.match(r'@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@', line)
        if m:
            if current is None:
                raise ToolError(f'apply_patch: hunk at line {i + 1} without preceding ---/+++ header lines; '
                                'allowed: unified diff (--- a/file, +++ b/file, @@ … @@)')
            hunk = Hunk(int(m.group(1)))
            current.hunks.append(hunk)
            i += 1
            while i < len(lines):
                body = lines[i]
                if body.startswith(('@@', '--- ')) and not (body.startswith('--- ') and i + 1 < len(lines)
                                                            and not lines[i + 1].startswith('+++ ')):
                    break
                if body.startswith('\\'):  # "\ No newline at end of file" refers to the line before
                    kind = hunk.lines[-1][0] if hunk.lines else ' '
                    hunk.no_eol_old = hunk.no_eol_old or kind in ' -'
                    hunk.no_eol_new = hunk.no_eol_new or kind in ' +'
                    i += 1
                    continue
                if body == '':
                    hunk.lines.append((' ', ''))
                elif body[0] in ' -+':
                    hunk.lines.append((body[0], body[1:]))
                elif body.startswith(_GIT_HEADER):
                    break
                else:
                    raise ToolError(f'apply_patch: line {i + 1} in hunk without prefix (" ", "-" or "+"): {body[:80]!r}; '
                                    'every context line starts with a space. Nothing written.')
                i += 1
            while hunk.lines and hunk.lines[-1] == (' ', ''):
                hunk.lines.pop()  # trailing blank lines from the transport, not context
            continue
        i += 1
    if not patches:
        raise ToolError('apply_patch: no file section found; allowed: unified diff with '
                        '"--- a/path", "+++ b/path" and "@@ -old +new @@" hunks (like git diff)')
    return patches


def _find_block(lines: list[str], block: list[str], hint: int) -> list[int]:
    n = len(block)
    exact = [i for i in range(len(lines) - n + 1) if lines[i:i + n] == block]
    if exact:
        return sorted(exact, key=lambda i: abs(i - hint))
    stripped = [b.strip() for b in block]
    return sorted((i for i in range(len(lines) - n + 1) if [l.strip() for l in lines[i:i + n]] == stripped),
                  key=lambda i: abs(i - hint))


def _apply_hunks(rel: str, content: str, hunks: list[Hunk]) -> str:
    newline = '\r\n' if '\r\n' in content else '\n'  # a CRLF file stays CRLF
    lines = content.splitlines()
    ending = content.endswith('\n') or not content

    def at_end(hunk: Hunk, end: int) -> None:
        nonlocal ending
        if end >= len(lines) and hunk.no_eol_new:
            ending = False
        elif end >= len(lines) and hunk.no_eol_old:
            ending = True
    shift = 0
    for number, hunk in enumerate(hunks, 1):
        old = [t for k, t in hunk.lines if k in ' -']
        new = [t for k, t in hunk.lines if k in ' +']
        if not old:  # pure insertion at a position
            pos = min(max(hunk.start + shift, 0), len(lines))
            lines[pos:pos] = new
            shift += len(new)
            at_end(hunk, pos + len(new))
            continue
        found = _find_block(lines, old, hunk.start - 1 + shift)
        if not found:
            preview = '\n'.join(old[:8])
            raise ToolError(f'apply_patch: hunk {number} in {rel} does not match (context/removed lines not '
                            f'found, not even with different whitespace). Searched for:\n{preview}\n'
                            'Allowed: context exactly as in read_file; nothing written.')
        pos = found[0]
        if len(found) > 1 and abs(found[1] - (hunk.start - 1 + shift)) == abs(pos - (hunk.start - 1 + shift)):
            raise ToolError(f'apply_patch: hunk {number} in {rel} matches ambiguously (lines '
                            f'{", ".join(str(f + 1) for f in found[:6])}); give more context; nothing written.')
        # Context lines keep the file's own text (the patch may differ in whitespace only).
        original = iter(lines[pos:pos + len(old)])
        replaced = []
        for kind, text in hunk.lines:
            if kind in ' -':
                line = next(original)
                if kind == ' ':
                    replaced.append(line)
            else:
                replaced.append(text)
        lines[pos:pos + len(old)] = replaced
        shift += len(replaced) - len(old)
        at_end(hunk, pos + len(replaced))
    return newline.join(lines) + (newline if ending and lines else '')


def t_apply_patch(ctx: ToolContext, a: dict) -> str:
    """Match every hunk against the planned state before writing any file."""
    planned: dict[Path, Mutation] = {}

    def entry(path: str) -> Mutation:
        full = ctx.ws.resolve(path)
        if full not in planned:
            original = file_state(full)
            planned[full] = Mutation(full, ctx.ws.rel(full), original, original)
        return planned[full]

    for fp in parse_unified(a['patch']):
        if fp.old is None and fp.new is None:
            raise ToolError('apply_patch: file section with /dev/null on both sides; allowed: a real path')
        source = entry(fp.old) if fp.old is not None else None
        target = entry(fp.new) if fp.new is not None else None
        if source is not None and source.after is None:
            raise ToolError(f'apply_patch: {source.rel} does not exist in the patch plan; nothing written.')
        if target is not None and target is not source and target.after is not None:
            raise ToolError(f'apply_patch: target {target.rel} already exists; nothing written.')
        current = source.after if source is not None else None
        owner = target if target is not None else source
        if target is None and not fp.hunks and current and current.data:
            raise ToolError(f'apply_patch: {source.rel} is not empty; give deletion hunks; nothing written.')
        if source is not None and target is not None and source is not target and not fp.hunks:
            source.after = None
            target.after = current
            continue
        before = _decode_text(current.data, source.rel) if current else ''
        after = _apply_hunks(owner.rel, before, fp.hunks) if fp.hunks else before
        owner.sent += sum(len(text) + 2 for hunk in fp.hunks for _, text in hunk.lines)
        if target is None and fp.hunks and after:
            raise ToolError(f'apply_patch: deletion hunks in {source.rel} leave content behind; nothing written.')
        if source is not None and source is not target:
            source.after = None
        if target is not None:
            mode = current.mode if current else (target.before.mode if target.before else None)
            target.after = FileState(after.encode(), mode)

    changes = commit(ctx, 'apply_patch', list(planned.values()))
    out = []
    for m in planned.values():
        if m.before is None and m.after is None:
            continue
        if m.after is None:
            out.append(f'{m.rel} deleted')
            continue
        before = m.before.data.decode('utf-8', 'replace') if m.before else ''
        after = m.after.data.decode('utf-8', 'replace')
        out.append(f'{m.rel} {"created" if m.before is None else "changed"}.{_note_syntax(m.path, before)}'
                   f'{edit_facts(ctx, m.rel, before, after)}\n{_diff(m.rel, before, after)}')
    return f'Patch applied to {len(out)} file(s).\n' + '\n'.join(out) + changes.warning


# ---- outline -----------------------------------------------------------------------------------
def _py_outline(text: str) -> list[str]:
    tree = ast.parse(text)
    out: list[str] = []

    def sig(node) -> str:
        try:
            args = ast.unparse(node.args)
        except Exception:
            args = '…'
        ret = f' -> {ast.unparse(node.returns)}' if getattr(node, 'returns', None) else ''
        return f'({args}){ret}'

    def walk(body, depth: int):
        for node in body:
            pad = '  ' * depth
            end = getattr(node, 'end_lineno', node.lineno)
            if isinstance(node, ast.ClassDef):
                bases = ', '.join(ast.unparse(b) for b in node.bases)
                out.append(f'{node.lineno:>5}-{end:<5} {pad}class {node.name}' + (f'({bases})' if bases else ''))
                walk(node.body, depth + 1)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                kind = 'async def' if isinstance(node, ast.AsyncFunctionDef) else 'def'
                deco = ''.join(f'@{ast.unparse(d)} ' for d in node.decorator_list)
                out.append(f'{node.lineno:>5}-{end:<5} {pad}{deco}{kind} {node.name}{sig(node)}')
                if depth == 0:
                    walk([n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))],
                         depth + 1)
            elif depth == 0 and isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names = [t.id for t in targets if isinstance(t, ast.Name) and (t.id.isupper() or t.id.startswith('__'))]
                if names:
                    out.append(f'{node.lineno:>5}       {", ".join(names)} = …')
    walk(tree.body, 0)
    return out


_REGEX_OUTLINE = {
    ('.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs', '.vue', '.svelte'): [
        r'^\s*(export\s+)?(default\s+)?(abstract\s+)?class\s+\w+',
        r'^\s*(export\s+)?(default\s+)?(async\s+)?function\*?\s*\w+\s*\(',
        r'^\s*(export\s+)?(const|let|var)\s+\w+\s*(:[^=]+)?=\s*(async\s*)?(\([^)]*\)|\w+)\s*(:[^=]+)?=>',
        r'^\s*(export\s+)?(interface|type|enum)\s+\w+',
        r'^\s+(public\s+|private\s+|protected\s+|static\s+|async\s+|readonly\s+|get\s+|set\s+)*(?!if\b|for\b|while\b|switch\b|return\b|catch\b)\w+\s*\([^;]*\)\s*(:[^{;]+)?\{\s*$'],
    ('.go',): [r'^func\s', r'^type\s+\w+'],
    ('.rs',): [r'^\s*(pub(\([^)]*\))?\s+)?(async\s+)?(unsafe\s+)?fn\s+\w+', r'^\s*(pub(\([^)]*\))?\s+)?(struct|enum|trait|mod|type)\s+\w+',
               r'^\s*impl\b'],
    ('.java', '.kt', '.cs', '.scala'): [r'^\s*(public|private|protected|internal|static|final|abstract|open|override|\s)*'
                                         r'(class|interface|enum|record|object|fun)\s+\w+',
                                         r'^\s*(public|private|protected|static|final|synchronized|\s)+[\w<>\[\],\s]+\s+\w+\s*\([^;]*$'],
    ('.c', '.h', '.cc', '.cpp', '.hpp'): [r'^[A-Za-z_][\w\s\*:<>,]*\s+\**[A-Za-z_][\w:]*\s*\([^;]*$', r'^\s*(struct|class|enum|namespace)\s+\w+'],
    ('.sh', '.bash'): [r'^\s*(function\s+)?[\w-]+\s*\(\)\s*\{?', r'^\s*function\s+[\w-]+'],
    ('.rb',): [r'^\s*(class|module|def)\s+'],
    ('.php',): [r'^\s*(abstract\s+|final\s+)?(class|interface|trait|function)\s+\w+', r'^\s*(public|private|protected|static|\s)+function\s+\w+'],
    ('.md', '.rst'): [r'^#{1,6}\s'],
    ('.css', '.scss'): [r'^[^\s@][^{]*\{\s*$', r'^@media'],
    ('.toml', '.ini', '.cfg'): [r'^\s*\[.+\]\s*$'],
    ('.yaml', '.yml'): [r'^[A-Za-z_][\w-]*\s*:'],
    ('.sql',): [r'^\s*create\s+(or\s+replace\s+)?(table|view|function|procedure|index|trigger)\b'],
}


def _regex_outline(suffix: str, text: str) -> Optional[list[str]]:
    for exts, patterns in _REGEX_OUTLINE.items():
        if suffix in exts:
            rx = [re.compile(p, re.I if suffix == '.sql' else 0) for p in patterns]
            def row(n, line):
                return f'{n:>5}       {line.rstrip()[:160]}' + ('…' if len(line.rstrip()) > 160 else '')
            return [row(n, line) for n, line in enumerate(text.splitlines(), 1)
                    if any(r.search(line) for r in rx)]
    return None


def outline_entries(text: str, suffix: str, regex: bool = True) -> tuple[Optional[list[str]], str]:
    """(symbols with lines, method) without running anything: Python by AST (on a syntax error by pattern),
    other file types by pattern (``regex``); (None, '') when kcode knows no outline for the type."""
    if suffix in ('.py', '.pyi'):
        try:
            return _py_outline(text), 'Python-AST'
        except SyntaxError as err:
            return ([f'{n:>5}       {l.rstrip()}' for n, l in enumerate(text.splitlines(), 1)
                     if re.match(r'\s*(async\s+def|def|class)\s', l)], f'regex (AST error line {err.lineno}: {err.msg})')
    if regex:
        entries = _regex_outline(suffix, text)
        if entries is not None:
            return entries, 'Regex'
    return None, ''


# ---- symbol search (search with symbol=NAME) ------------------------------------------------------
# Definitions in other languages by pattern (no ctags/tree-sitter dependency): keyword + name, a name bound to a
# function, a Go method, a C-like function head. Every other whole-word occurrence is a reference.
_DEF_PATTERNS = (r'\b(class|def|function\*?|func|fn|struct|interface|type|enum|trait|module|record|object|const|let|var|'
                 r'val|macro_rules!|namespace|union|typedef)\s+{name}\b',
                 r'\b{name}\s*[:=]\s*(async\s*)?(function\b|\([^)]*\)\s*(:[^=]+)?=>|\w+\s*=>)',
                 r'^\s*func\s*\([^)]*\)\s*{name}\s*\(',
                 r'^\s*(?!return\b|else\b|new\b)[\w:<>\[\],\*&\s]+[\s\*&]{name}\s*\([^;]*$')
_COMMENT = re.compile(r'^\s*(//|#|\*|/\*|--)')


def _py_symbol(text: str, name: str) -> Optional[tuple[list, list]]:
    """(definitions, references) of ``name`` in Python source by AST; None on a syntax error."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    defs: dict[int, str] = {}
    refs: set[int] = set()

    def visit(node, scope_is_function: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and child.name == name:
                defs[child.lineno] = 'class' if isinstance(child, ast.ClassDef) else 'def'
            elif (not scope_is_function and isinstance(child, (ast.Assign, ast.AnnAssign))
                  and any(isinstance(t, ast.Name) and t.id == name
                          for t in (child.targets if isinstance(child, ast.Assign) else [child.target]))):
                defs[child.lineno] = 'Zuweisung'
            elif isinstance(child, ast.Name) and child.id == name:
                refs.add(child.lineno)
            elif isinstance(child, ast.Attribute) and child.attr == name:
                refs.add(child.end_lineno or child.lineno)
            elif isinstance(child, ast.alias) and name in (child.name.split('.')[-1], child.asname):
                refs.add(child.lineno)
            elif isinstance(child, ast.keyword) and child.arg == name:
                refs.add(child.value.lineno)
            inner = scope_is_function or isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
            visit(child, inner)
    visit(tree, False)
    return sorted(defs.items()), sorted(refs - set(defs))


def _regex_symbol(text: str, name: str) -> tuple[list, list]:
    word = re.compile(rf'(?<![\w$]){re.escape(name)}(?![\w$])')
    def_rx = [re.compile(p.format(name=re.escape(name))) for p in _DEF_PATTERNS]
    defs, refs = [], []
    for number, line in enumerate(text.splitlines(), 1):
        if not word.search(line) or _COMMENT.match(line):
            continue
        if any(r.search(line) for r in def_rx):
            defs.append((number, 'Definition'))
        else:
            refs.append(number)
    return defs, refs


def symbol_rows(ctx: ToolContext, root: Path, name: str, glob: str = '') -> tuple[list[str], list[str], str]:
    """Definitions (file:line: text) and references (file:line) of ``name`` below ``root``: Python by AST,
    other files by pattern. Only files containing the name as a word are read (ripgrep -l, else a walk)."""
    from .tools import _walk
    files: list[Path] = []
    if shutil.which('rg'):
        cmd = ['rg', '-l', '-w', '-F', '--hidden', '--glob', '!.git', '--color=never']
        if glob:
            cmd += ['--glob', glob]
        proc = subprocess.run(cmd + ['-e', name, str(root)], capture_output=True, text=True, errors='replace',
                              cwd=ctx.ws.repo)
        files = [Path(line) for line in proc.stdout.splitlines() if line]
    else:
        word = re.compile(rf'\b{re.escape(name)}\b')
        for path in _walk(root if root.is_dir() else root.parent, ctx.ws.repo):
            if (root.is_file() and path != root) or (glob and not path.match(glob)):
                continue
            try:
                if word.search(path.read_text(encoding='utf-8')):
                    files.append(path)
            except (UnicodeDecodeError, OSError):
                continue
    defs, refs, methods = [], [], set()
    for path in sorted(files, key=lambda p: ctx.ws.rel(p)):
        try:
            text = path.read_text(encoding='utf-8')
        except (UnicodeDecodeError, OSError):
            continue
        rel = ctx.ws.rel(path)
        found = _py_symbol(text, name) if path.suffix in ('.py', '.pyi') else None
        methods.add('Python-AST' if found is not None else 'patterns')
        found_defs, found_refs = found if found is not None else _regex_symbol(text, name)
        lines = text.splitlines()
        defs += [f'{rel}:{n}: ' + (lines[n - 1].strip()[:160] + ('… (full line via read_file at that line)'
                                                                  if len(lines[n - 1].strip()) > 160 else ''))
                 for n, _ in found_defs]
        refs += [f'{rel}:{n}' for n in found_refs]
    return defs, refs, ' + '.join(sorted(methods)) or 'patterns'


def t_outline(ctx: ToolContext, a: dict) -> str:
    full = ctx.ws.resolve(a['path'], must_exist=True)
    rel = ctx.ws.rel(full)
    text = _read_text(full, rel)
    suffix = full.suffix.lower()
    total = text.count('\n') + 1
    entries, method = outline_entries(text, suffix, regex=False)
    command = f'ctags -x --sort=no {_q(rel)}'
    if entries is None and shutil.which('ctags') and ctx.shell.allowed_without_question(command):
        # the same permission path as the shell (rules, plan mode); never a question for this helper: else by pattern
        proc = ctx.shell.run(command, 60)
        if proc.exit_code == 0 and proc.output.strip():
            entries, method = [l.rstrip() for l in proc.output.splitlines()], 'ctags'
    if entries is None:
        entries = _regex_outline(suffix, text)
        method = 'Regex'
    if entries is None:
        raise ToolError(f'outline: no outline for file type {suffix or "(no extension)"!r}; allowed: .py and '
                        f'{", ".join(sorted({e for k in _REGEX_OUTLINE for e in k}))} (or install ctags). '
                        f'Alternative: search(pattern=..., path={rel!r})')
    if not entries:
        return f'{rel} ({total} lines, {method}): no symbols found'
    offset, limit = a.get('offset', 1), a.get('limit', 400)
    page, first, last, count = page_lines('\n'.join(entries), offset, limit, ctx.inline_chars - 400,
                                          rest=f"; full line: read_file(path={rel!r}, offset={{line}})")
    rows = page.split('\n')
    for i, row in enumerate(rows):
        if '…[line shortened' not in row or first - 1 + i >= len(entries):
            continue
        entry = entries[first - 1 + i]
        m = re.match(r'\s*(\d+)', entry)
        parts = entry.split()
        actual = (int(m.group(1)) if m else int(parts[2]) if len(parts) >= 3 and parts[2].isdigit()
                  else first + i)
        rows[i] = row.replace(f'offset={first + i})', f'offset={actual})', 1)
    page = '\n'.join(rows)
    if offset > count:
        raise ToolError(f'outline: offset got {offset}; allowed: 1–{count}')
    more = count - last
    tail = f'\n… {more} more: outline(path={rel!r}, offset={last + 1})' if more > 0 else ''
    return (f'{rel} ({total} lines, {method}) symbols {first}–{last} of {count} (line[-end] symbol); '
            f'content with read_file(path={rel!r}, offset=<line>):\n{page}{tail}')


def _q(text: str) -> str:
    import shlex
    return shlex.quote(text)


# ---- diagnostics -------------------------------------------------------------------------------
def _tool_path(ctx: ToolContext, name: str) -> Optional[str]:
    """A checker from the repository first (.venv/bin, node_modules/.bin), then PATH."""
    for local in (ctx.ws.repo / '.venv' / 'bin' / name, ctx.ws.repo / 'venv' / 'bin' / name,
                  ctx.ws.repo / 'node_modules' / '.bin' / name):
        if local.is_file() and os.access(local, os.X_OK):
            return str(local)
    return shutil.which(name)


def _has_any(repo: Path, *names: str) -> bool:
    return any(list(repo.glob(n)) for n in names)


def detect_checkers(ctx: ToolContext, files: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """(name, command) per available checker for these files; plus names of missing ones."""
    repo = ctx.ws.repo
    sfx = {Path(f).suffix.lower() for f in files}
    run: list[tuple[str, str]] = []
    missing: list[str] = []

    def files_of(*exts: str) -> str:
        return ' '.join(_q(f) for f in files if Path(f).suffix.lower() in exts)

    py = files_of('.py', '.pyi')
    if py:
        for name, cmd in (('ruff', '{t} check --output-format=concise --no-cache {f}'),
                          ('pyright', '{t} {f}'),
                          ('mypy', '{t} --no-error-summary --hide-error-context --no-color-output {f}')):
            tool = _tool_path(ctx, name)
            if tool:
                run.append((name, cmd.format(t=_q(tool), f=py)))
            else:
                missing.append(name)
    js = files_of('.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs', '.vue')
    if js:
        eslint = _tool_path(ctx, 'eslint')
        if eslint and _has_any(repo, 'eslint.config.*', '.eslintrc*'):
            run.append(('eslint', f'{_q(eslint)} --format unix {js}'))
        else:
            missing.append('eslint (no eslint config)' if eslint else 'eslint')
        if sfx & {'.ts', '.tsx', '.vue'}:
            tsc = _tool_path(ctx, 'tsc')
            if tsc and (repo / 'tsconfig.json').is_file():
                run.append(('tsc', f'{_q(tsc)} --noEmit -p . --pretty false'))
            else:
                missing.append('tsc' + (' (no tsconfig.json)' if tsc else ''))
    if '.rs' in sfx:
        if shutil.which('cargo') and (repo / 'Cargo.toml').is_file():
            run.append(('cargo check', 'cargo check --quiet --message-format short'))
        else:
            missing.append('cargo check')
    if '.go' in sfx:
        if shutil.which('go') and (repo / 'go.mod').is_file():
            dirs = sorted({'./' + str(Path(f).parent) if str(Path(f).parent) != '.' else '.' for f in files
                           if f.endswith('.go')})
            run.append(('go vet', 'go vet ' + ' '.join(_q(d) for d in dirs)))
        else:
            missing.append('go vet')
    sh = files_of('.sh', '.bash')
    if sh:
        tool = shutil.which('shellcheck')
        if tool:
            run.append(('shellcheck', f'{_q(tool)} -f gcc {sh}'))
        else:
            missing.append('shellcheck')
    return run, missing


def t_diagnostics(ctx: ToolContext, a: dict) -> str:
    raw = a.get('paths') or []
    if raw:
        files = []
        for p in raw:
            full = ctx.ws.resolve(str(p), must_exist=True)
            if full.is_dir():
                files += [ctx.ws.rel(f) for f in full.rglob('*') if f.is_file() and '.git' not in f.parts
                          and not any(x in f.parts for x in ('node_modules', '.venv', 'venv', '__pycache__'))]
            else:
                files.append(ctx.ws.rel(full))
    else:
        files = [p for p in changed_files(ctx.ws) if (ctx.ws.repo / p).is_file()]
    if not files:
        return ('diagnostics: no changed files; allowed: paths=["src/x.py", "src/"] for specific files/'
                'directories')
    sections: list[str] = []
    builtin = [f'{f}: {problem}' for f in files if (problem := syntax_problem(ctx.ws.repo / f))]
    sections.append(f'## Syntax (built-in): {"no findings" if not builtin else f"{len(builtin)} findings"}'
                    + ('\n' + '\n'.join(builtin) if builtin else ''))
    checkers, missing = detect_checkers(ctx, files)
    wanted = set(a.get('checkers') or [])
    for name, command in checkers:
        if wanted and name not in wanted:
            continue
        refusal = ctx.shell.check(command)  # the same decision as a visible shell command (rules, mode, plan)
        if refusal:
            sections.append(f'## {name}: skipped (not run)\n$ {command}\n{refusal}')
            ctx.facts.refused.append(f'diagnostics ({name}): {refusal[:300]}')
            continue
        start = time.monotonic()
        result = ctx.shell.run(command, a.get('timeout_s'))
        body = result.output.strip()
        state = 'no findings' if result.exit_code == 0 else f'findings (exit {result.exit_code})'
        sections.append(f'## {name}: {state}, {time.monotonic() - start:.1f}s\n$ {command}' + (f'\n{body}' if body else ''))
        if result.interrupted:  # Ctrl-C ends this diagnostics call, not only the one checker
            sections.append('Remaining checkers skipped (Ctrl-C).')
            break
    if missing:
        sections.append('Not available (skipped): ' + ', '.join(missing))
    files_text = ', '.join(files[:20]) + (
        f' (+{len(files) - 20} more; pass paths=[...] or check them individually)' if len(files) > 20 else '')
    return f'Diagnostics for {len(files)} file(s): {files_text}\n\n' + \
        '\n\n'.join(sections)


# ---- git history -------------------------------------------------------------------------------
def _rev(value: str, name: str = 'rev') -> str:
    value = value.strip()
    if not value or value.startswith('-') or any(c in value for c in '\n\0'):
        raise ToolError(f'{name} got {value!r}; allowed: commit, branch, tag or e.g. "HEAD~2" (no leading "-")')
    return value


def _paged_git(ctx: ToolContext, tool: str, text: str, offset: int, limit: int, call: str) -> str:
    if not text.strip():
        return f'{tool}: (no output)'
    page, first, last, total = page_lines(text, offset, limit, ctx.inline_chars - 300,
                                          rest='; full line: shell (git show/log/blame or read_file)')
    if offset > total:
        raise ToolError(f'{tool}: offset got {offset}; allowed: 1–{total}')
    more = total - last
    tail = f'\n… {more} more lines: {call}offset={last + 1})' if more > 0 else ''
    return f'{tool} lines {first}–{last} of {total}:\n{page}{tail}'


def t_git_log(ctx: ToolContext, a: dict) -> str:
    args = ['log', '--no-color', '--date=short', '--format=%h %ad %an%d %s']
    if a.get('rev'):
        args.append(_rev(a['rev']))
    if a.get('grep'):
        args += ['-i', f'--grep={a["grep"]}']
    if a.get('stat'):
        args.append('--stat')
    path = a.get('path')
    if path:
        args += ['--follow', '--', ctx.ws.rel(ctx.ws.resolve(path))] if not ctx.ws.resolve(path).is_dir() \
            else ['--', ctx.ws.rel(ctx.ws.resolve(path))]
    proc = git(ctx.ws, *args)
    if proc.returncode:
        raise ToolError(f'git_log: {proc.stderr.strip()[:300]}')
    same = ''.join(f'{k}={a[k]!r}, ' for k in ('path', 'rev', 'grep', 'stat') if a.get(k))
    return _paged_git(ctx, 'git_log', proc.stdout, a.get('offset', 1), a.get('limit', 50), f'git_log({same}')


def t_git_show(ctx: ToolContext, a: dict) -> str:
    rev = _rev(a.get('rev') or 'HEAD')
    path = a.get('path')
    if path and a.get('file_content'):
        rel = ctx.ws.rel(ctx.ws.resolve(path))
        proc = git(ctx.ws, 'show', f'{rev}:{rel}')
    else:
        args = ['show', '--no-color', '--no-ext-diff', '--no-textconv', '--format=commit %H%nAuthor: %an <%ae>%nDate: %ad%n%n%B',
                '--stat', '--patch', rev]
        if path:
            args += ['--', ctx.ws.rel(ctx.ws.resolve(path))]
        proc = git(ctx.ws, *args)
    if proc.returncode:
        raise ToolError(f'git_show: {proc.stderr.strip()[:300]}')
    return _paged_git(ctx, 'git_show', proc.stdout, a.get('offset', 1), a.get('limit', 400),
                      f'git_show(rev={rev!r}, ' + (f'path={path!r}, ' if path else ''))


def t_git_blame(ctx: ToolContext, a: dict) -> str:
    full = ctx.ws.resolve(a['path'], must_exist=True)
    rel = ctx.ws.rel(full)
    args = ['blame', '--date=short', '-w']
    start, end = a.get('start_line'), a.get('end_line')
    if start or end:
        args += ['-L', f'{start or 1},{end or ""}']
    if a.get('rev'):
        args.append(_rev(a['rev']))
    proc = git(ctx.ws, *args, '--', rel)
    if proc.returncode:
        raise ToolError(f'git_blame: {proc.stderr.strip()[:300]}')
    return _paged_git(ctx, 'git_blame', proc.stdout, a.get('offset', 1), a.get('limit', 200),
                      f'git_blame(path={rel!r}, ')
