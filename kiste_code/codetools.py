"""Coding tools beyond read/edit: glob, multi_edit, apply_patch, outline, diagnostics, git history.

Same rules as ``tools.py``: paged results that name the next call, refusals that name the value
received and what is allowed, file access only inside the repository. Everything here is
standard library plus whatever checker the machine already has (ruff, pyright, mypy, eslint, tsc,
cargo, go, shellcheck, ctags) – detected per call, never installed.
"""
from __future__ import annotations

import ast
import functools
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .sandbox import PathError
from .storage import page_lines, split_lines
from .textedit import BOM, decode_file, indent_of, indent_unit, replace_lines, shown
from .tools import (INDENT_NOTE, FileState, Mutation, TextFile, ToolContext, ToolError, _call, _closest, _coerce_arg, _diff,
                    _lf, _globs, _is_binary, _nearest_files, _note_syntax, _read_text, _typographic, apply_edit, at_rev,
                    changed_files, commit, edit_facts, edit_state, existing, file_state, git, git_failed, git_path,
                    hit_excerpts, new_file_summary, param_alias, save_edit, syntax_problem, syntax_problem_text)

GLOB_LIMIT = 200


# ---- glob --------------------------------------------------------------------------------------
def _braces(pattern: str) -> list[str]:
    """``*.{ts,tsx}`` as its alternatives (also with wildcards inside)."""
    m = re.search(r'\{([^{}]*,[^{}]*)\}', pattern)
    return [p for part in m.group(1).split(',') for p in _braces(pattern[:m.start()] + part.strip() + pattern[m.end():])] \
        if m else [pattern]


def glob_match(pattern: str, rel: str, ignore_case: bool = False) -> bool:
    """A pattern without "/" matches the file name, with "/" the path."""
    return bool(glob_regex(pattern, ignore_case).match(rel if '/' in pattern else rel.rsplit('/', 1)[-1]))


@functools.lru_cache(maxsize=256)
def glob_regex(pattern: str, ignore_case: bool = False) -> re.Pattern:
    """Glob with ``**`` (any depth), ``*``/``?`` (inside one path part), ``[...]`` classes and ``{a,b}``."""
    return re.compile('(?:' + '|'.join(_glob_part(p) for p in _braces(pattern)) + r')\Z', re.I if ignore_case else 0)


def _glob_part(pattern: str) -> str:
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
        else:
            out.append(re.escape(c))
        i += 1
    return ''.join(out)


def repo_files(ctx: ToolContext, include_ignored: bool = False) -> list[str]:
    """Tracked + untracked files (``.gitignore`` respected unless ``include_ignored``)."""
    args = ['ls-files', '-z', '--cached', '--others']
    if not include_ignored:
        args.append('--exclude-standard')
    proc = git(ctx.ws, *args)
    files = sorted({p for p in proc.stdout.split('\0') if p and (ctx.ws.repo / p).is_file()})
    return files


def files_below(ctx: ToolContext, base: str, globs: list[str]) -> list[str]:
    """Files of a directory (or the one file) that match one of ``globs``."""
    return [rel for rel in repo_files(ctx) if (base in ('.', rel) or rel.startswith(base.rstrip('/') + '/'))
            and (not globs or any(glob_match(g, rel) for g in globs))]


def _glob_patterns(ctx: ToolContext, parts: list[str]) -> list[str]:
    """Patterns from the repository's root ("./src/*.py", an absolute path); a directory means everything in it."""
    out = []
    for part in parts:
        part = part.removeprefix(str(ctx.ws.repo)).lstrip('/') if part.startswith('/') else part.removeprefix('./')
        if part.startswith(f'{ctx.ws.repo.name}/') and not (ctx.ws.repo / ctx.ws.repo.name).exists():
            part = part.split('/', 1)[1]  # written from the directory above
        if part in ('', '.') or not re.search(r'[*?\[{]', part) and (ctx.ws.repo / part).is_dir():
            part = f'{part.strip("./")}/**'.lstrip('/')
        out.append(part)
    return out


def t_glob(ctx: ToolContext, a: dict) -> str:
    pattern = a.get('pattern', '**/*').strip() or '**/*'
    root = existing(ctx, a.get('path', '.'), reading=True)
    base = ctx.ws.rel(root)
    prefix = '' if base == '.' else base.rstrip('/') + '/'
    files = [rel for rel in repo_files(ctx, bool(a.get('include_ignored'))) if rel.startswith(prefix) or rel == base]

    def matching(parts: list[str]) -> tuple[list[str], str]:
        patterns = _glob_patterns(ctx, parts)
        for ignore_case, note in ((False, ''), (True, ' (only with other upper/lower case)')):
            if found := [rel for rel in files if any(glob_match(p, rel.removeprefix(prefix), ignore_case)
                                                     or prefix and p.startswith(prefix) and glob_match(p, rel, ignore_case)
                                                     for p in patterns)]:
                return found, note
        return [], ''
    hits, note = ([pattern], '') if pattern in files else matching([pattern])
    several = re.findall(r'(?:[^,\s{]|\{[^}]*\}?)+', pattern)
    if not hits and len(several) > 1 and all(re.search(r'[*?\[{./]', part) for part in several):
        hits, note = matching(several)
        note = f' ({" and ".join(several)})' + note
    if a.get('sort') == 'mtime':
        hits.sort(key=lambda r: (ctx.ws.repo / r).stat().st_mtime, reverse=True)
    total = len(hits)
    if not total:
        word = re.sub(r'[*?\[\]{}].*$|^.*/', '', pattern.rstrip('/').rsplit('/', 1)[-1])
        near = ([rel for rel in files if word.lower() in rel.lower()][:5] or _nearest_files(ctx, word)) if len(word) > 2 else []
        return (f'No files for pattern={pattern!r} under {base} (.gitignore respected'
                + ('' if a.get('include_ignored') else '; include_ignored=true shows ignored ones') + ')'
                + (f'. Similar names: {", ".join(near)}' if near else ''))
    offset, limit = a.get('offset', 1), a.get('limit', GLOB_LIMIT)
    if offset > total:
        raise ToolError(f'glob: offset got {offset}; allowed: 1–{total}')
    page = hits[offset - 1: offset - 1 + limit]
    more = total - (offset - 1 + len(page))
    nxt = _call('glob', a, ('pattern', 'path', 'sort', 'include_ignored', 'limit'), offset=offset + len(page))
    tail = f'\n… {more} more: {nxt}' if more > 0 else ''
    return f'Files {offset}–{offset + len(page) - 1} of {total}{note}:\n' + '\n'.join(page) + tail


# ---- multi_edit --------------------------------------------------------------------------------
def _edit_entry(rel: str, n: int, edit: object, outer: str) -> tuple[str, str, bool]:
    """(old, new, replace_all) of one entry, with the parameter names other harnesses use; no key is ignored."""
    label = f'multi_edit entry {n}'
    if isinstance(edit, str) and edit.lstrip().startswith('{'):
        try:
            edit = json.loads(edit, strict=False)
        except json.JSONDecodeError:
            pass
    allowed = 'allowed: {old_string, new_string, replace_all?} – nothing changed'
    if not isinstance(edit, dict):
        raise ToolError(f'{label}: got {edit!r}; {allowed}')
    entry: dict = {}
    for key, value in edit.items():
        name = key if key in ('old_string', 'new_string', 'replace_all', 'path') else param_alias('multi_edit', key)
        if name == 'path':
            if str(value) not in (outer, rel):
                raise ToolError(f'{label}: is for {value!r}, this call edits {rel}; one multi_edit per file – nothing changed')
        elif name not in ('old_string', 'new_string', 'replace_all') or name in entry:
            raise ToolError(f'{label}: unknown or repeated key {key!r}; {allowed}')
        elif value is not None:
            entry[name] = value
    if 'old_string' not in entry or 'new_string' not in entry:
        raise ToolError(f'{label}: got {edit!r}; {allowed}')
    return (_coerce_arg(label, 'old_string', entry['old_string'], {'type': 'string'}),
            _coerce_arg(label, 'new_string', entry['new_string'], {'type': 'string'}),
            _coerce_arg(label, 'replace_all', entry.get('replace_all', False), {'type': 'boolean'}))


def t_multi_edit(ctx: ToolContext, a: dict) -> str:
    full = existing(ctx, a['path'])
    rel = ctx.ws.rel(full)
    file = TextFile.load(full, rel, edit_state(full, rel))
    if not a['edits']:
        raise ToolError('multi_edit: edits got []; allowed: list of {old_string, new_string[, replace_all]}')
    edits = [_edit_entry(rel, n, edit, a['path']) for n, edit in enumerate(a['edits'], 1)]
    updated, notes = file.content, []
    for n, (old, new, every) in enumerate(edits, 1):
        try:
            updated, note = apply_edit(updated, _lf(old), _lf(new), every, rel, tool=f'multi_edit entry {n}')
        except ToolError as err:
            raise ToolError(f'{err} – none of the {len(edits)} edits written (all or nothing).') from None
        if note:
            notes.append(f'entry {n}{note}')
    if updated == file.content:
        return f'{rel} unchanged ({len(edits)} entries without effect).'
    return save_edit(ctx, 'multi_edit', file, updated, sum(len(old) + len(new) for old, new, _ in edits),
                     f'{rel} changed ({len(edits)} edits).' + ('\n' + '; '.join(notes) if notes else ''))


# ---- apply_patch (unified diff, tolerant to wrong or missing line numbers) ----------------------
@dataclass
class Hunk:
    start: Optional[int] = None  # old start line from the header (a hint only; None: "@@", "@@ def f():", no header)
    count: int = 1  # old line count from the header: 0 = insert after line ``start``
    anchors: list = field(default_factory=list)  # text behind @@: lines that stand before the change
    lines: list = field(default_factory=list)  # (' '|'-'|'+', text)
    no_eol_old: bool = False  # "\\ No newline at end of file" after the old side's last line
    no_eol_new: bool = False  # ... after the new side's last line


@dataclass
class FilePatch:
    old: Optional[str]
    new: Optional[str]
    hunks: list = field(default_factory=list)
    delete: bool = False  # "*** Delete File": the whole file, without its lines

    @property
    def name(self) -> str:
        return self.new or self.old or ''


PATCH_FORMAT = ('allowed: a unified diff (like git diff):\n--- a/path/file.py\n+++ b/path/file.py\n@@ -12,3 +12,3 @@\n'
                ' unchanged line\n-removed line\n+added line\n')
_GIT_HEADER = re.compile(r'diff --git |index [0-9a-f]+\.\.|(new|deleted) file mode \d|(dis)?similarity index \d|'
                         r'rename (from|to) |copy (from|to) |(old|new) mode \d|Binary files ')
_HUNK_HEAD = re.compile(r'@@+ *-(\d+)(?:,(\d+))?(?: *\+\d+(?:,\d+)?)? *(?:@@+)?(.*)')
_SECTION = re.compile(r'\*\*\* (Update|Add|Delete) File: *(.*\S)')
_MARKERS = ('*** Begin Patch', '*** End Patch', '*** End of File')


def _strip_prefix(path: str) -> Optional[str]:
    path = path.split('\t', 1)[0].strip()
    if path == '/dev/null':
        return None
    if path.startswith(('a/', 'b/')):
        path = path[2:]
    return path


def _hunk(line: str) -> Hunk:
    m = _HUNK_HEAD.match(line)
    text = (m.group(3) if m else line).strip('@ \t')
    anchors = [text] if text.strip('.… ') else []
    return Hunk(int(m.group(1)), int(m.group(2) or 1), anchors) if m else Hunk(anchors=anchors)


def parse_unified(text: str) -> list[FilePatch]:
    """The file sections of a patch: unified diff, also with "@@" without line numbers or without any "@@", and the
    "*** Begin Patch" form some models are trained on. Every line is accounted for: one that is neither header
    nor hunk line is refused, never skipped."""
    patches: list[FilePatch] = []
    lines = split_lines(text)
    while lines and lines[0].strip().startswith('```'):  # a patch wrapped in a Markdown fence
        lines.pop(0)
    while lines and (lines[-1].strip().startswith('```') or not lines[-1].strip()):
        lines.pop()
    current: Optional[FilePatch] = None
    hunk: Optional[Hunk] = None
    i = 0
    while i < len(lines):
        line, following = lines[i], lines[i + 1] if i + 1 < len(lines) else ''
        i += 1
        section = _SECTION.match(line)
        if line.startswith('--- ') and following.startswith('+++ '):
            current, hunk = FilePatch(_strip_prefix(line[4:]), _strip_prefix(following[4:])), None
            patches.append(current)
            i += 1
        elif section:
            kind, path = section.groups()
            current, hunk = FilePatch(None if kind == 'Add' else path, None if kind == 'Delete' else path,
                                      delete=kind == 'Delete'), None
            patches.append(current)
            if following.startswith('*** Move to:'):
                current.new = following.split(':', 1)[1].strip()
                i += 1
        elif (line.startswith('rename from ') and following.startswith('rename to ')
                and not any(line.startswith('--- ') for line in lines[i + 1:i + 3])):  # git: rename to, index, ---
            current, hunk = FilePatch(line.removeprefix('rename from '), following.removeprefix('rename to ')), None
            patches.append(current)
            i += 1
        elif line.startswith('@@'):
            if current is None:
                raise ToolError(f'apply_patch: hunk at line {i} without preceding ---/+++ header lines; {PATCH_FORMAT}')
            stacked = hunk is not None and not hunk.lines  # "@@ class A" and "@@ def f" one below the other
            anchors = hunk.anchors if stacked else []
            if stacked:
                current.hunks.pop()
            hunk = _hunk(line)
            hunk.anchors = anchors + hunk.anchors
            current.hunks.append(hunk)
        elif current is None or line.strip() in _MARKERS:
            continue
        elif _GIT_HEADER.match(line):
            hunk = None
        elif line.startswith('\\'):  # "\ No newline at end of file" refers to the line before
            if hunk is not None:
                kind = hunk.lines[-1][0] if hunk.lines else ' '
                hunk.no_eol_old = hunk.no_eol_old or kind in ' -'
                hunk.no_eol_new = hunk.no_eol_new or kind in ' +'
        elif not line:
            if hunk is not None:
                hunk.lines.append((' ', ''))
        elif line[0] in ' -+':
            if hunk is None:
                hunk = Hunk()
                current.hunks.append(hunk)
            hunk.lines.append((line[0], line[1:]))
        elif current.old is None:
            raise ToolError(f'apply_patch: line {i} of the new file {current.new} without its "+": {line[:80]!r}; nothing written. '
                            'Allowed: "+" before every line, or write_file with path and content')
        else:
            raise ToolError(f'apply_patch: line {i} in hunk without prefix (" ", "-" or "+"): {line[:80]!r}; nothing written. '
                            f'Every unchanged line starts with one extra space: {(" " + line)[:80]!r}')
    for fp in patches:
        for hunk in fp.hunks:
            while hunk.lines and hunk.lines[-1] == (' ', ''):
                hunk.lines.pop()  # trailing blank lines from the transport, not context
            if fp.old is None:  # a blank line of a new file, also without its "+"
                hunk.lines = [('+', '') if line == (' ', '') else line for line in hunk.lines]
        fp.hunks = [hunk for hunk in fp.hunks if hunk.lines]
        for number, hunk in enumerate(fp.hunks, 1):
            if all(kind == ' ' for kind, _ in hunk.lines):
                raise ToolError(f'apply_patch: hunk {number} in {fp.name} has only unchanged lines; nothing written. '
                                'Allowed: "-" before each removed line and "+" before each added line')
        if not fp.hunks and not fp.delete and fp.old == fp.new:
            raise ToolError(f'apply_patch: the section for {fp.name} has no changed lines; nothing written; {PATCH_FORMAT}')
    if not patches:
        raise ToolError(f'apply_patch: no file section found; {PATCH_FORMAT}')
    return patches


def _windows(lines: list[str], block: list[str]) -> tuple[list[int], str]:
    """(0-based places of ``block``, note): exact, else up to blanks, else up to typographic characters."""
    for norm, note in ((lambda line: line.removesuffix('\r'), ''), (str.strip, INDENT_NOTE),
                       (_typographic, INDENT_NOTE + ' (typographic characters like “” – too)')):
        have, want = [norm(line) for line in lines], [norm(line) for line in block]
        if found := [i for i in range(len(have) - len(want) + 1) if have[i] == want[0] and have[i:i + len(want)] == want]:
            return found, note
    return [], ''


def _behind_anchor(lines: list[str], anchors: list[str], found: list[int]) -> Optional[int]:
    """The first of ``found`` inside the block that the text behind @@ names ("@@ def total(self):")."""
    at = -1
    for anchor in anchors:
        places = [i for i in range(at + 1, len(lines)) if lines[i].strip().startswith(anchor.strip())]
        if not places or len(places) > 1 and anchor == anchors[-1]:
            return None
        at = places[0]
    if at < 0:
        return None
    depth = len(indent_of(lines[at]))
    for i in range(at, len(lines)):
        if i in found:
            return i
        if i > at and lines[i].strip()[:1] not in ('', ')', ']', '}', '{', '#') and len(indent_of(lines[i])) <= depth:
            return None
    return None


def _place(rel: str, number: int, hunk: Hunk, old: list[str], lines: list[str], shift: int) -> tuple[int, str]:
    """(0-based line, note) where the hunk belongs: its only place, else the one its line number or anchor names."""
    label = f'apply_patch: hunk {number} in {rel}'
    if not old:
        if not lines or hunk.count == 0 and hunk.start is not None and hunk.start + shift <= len(lines):
            return (hunk.start or 0) + shift if lines else 0, ''
        near = lines[min(max((hunk.start or 1) - 1 + shift, 0), len(lines) - 1)]
        raise ToolError(f'{label} has only added lines, so their place is not clear; nothing written. Allowed: the unchanged line '
                        f'before them as well, starting with a space, e.g.\n {near}\n+{hunk.lines[0][1]}')
    found, note = _windows(lines, old)
    if not found:
        fresh = [text for kind, text in hunk.lines if kind in ' +']
        done = _windows(lines, fresh)[0] if fresh else []
        raise ToolError(f'{label} does not match: its unchanged and removed lines do not stand one below the other in the file, '
                        'not even with different whitespace; nothing written.'
                        + (f' The new lines already stand from line {done[0] + 1}: if this change was made before, nothing is left '
                           'to do.' if done else '')
                        + _closest('\n'.join(lines), '\n'.join(old), rel)
                        + '\nAllowed: unchanged and removed lines exactly as in read_file (without the line number prefix)')
    hint = hunk.start - 1 + shift if hunk.start else None
    if hint is not None and not note and min(abs(i - hint) for i in found) > 3 and any(line.strip() for line in old) \
            and [line.strip() for line in lines[hint:hint + len(old)]] == [line.strip() for line in old]:
        return hint, INDENT_NOTE  # right at its line number up to the indentation; the same text elsewhere is not meant
    if len(found) == 1:
        return found[0], note
    if hint is not None:
        near = sorted(found, key=lambda i: abs(i - hint))
        if near[0] == hint or abs(near[0] - hint) <= 3 and abs(near[1] - hint) >= 10:
            return near[0], note
    if (at := _behind_anchor(lines, hunk.anchors, found)) is not None:
        return at, note
    raise ToolError(f'{label} matches ambiguously: {len(found)} places (lines {", ".join(str(i + 1 - shift) for i in found[:8])}); '
                    f'nothing written.\n{hit_excerpts(chr(10).join(lines), found, len(old), rel)}\n'
                    f'Allowed: the number of the right line in the header (@@ -{found[0] + 1 - shift},{len(old)} … @@ is the first '
                    'place), or one more unchanged line that stands only there')


def _apply_hunks(rel: str, content: str, hunks: list[Hunk]) -> tuple[str, list[str]]:
    """(new content, notes). Lines outside the hunks and unchanged lines keep the file's text byte for byte."""
    lines = content.split('\n')
    ending = not lines[-1]
    if ending:
        lines.pop()
    unit, shift, notes, loose = indent_unit(lines), 0, [], []
    ordered = list(enumerate(hunks, 1))
    if all(hunk.start is not None for hunk in hunks):
        ordered.sort(key=lambda item: item[1].start)  # the line numbers are those of the unchanged file
    for number, hunk in ordered:
        old = [text for kind, text in hunk.lines if kind in ' -']
        new = [text for kind, text in hunk.lines if kind in ' +']
        pos, note = _place(rel, number, hunk, old, lines, shift)
        have = lines[pos:pos + len(old)]
        block = replace_lines(have, old, new, unit) if old else new
        if note:
            loose.append((number, pos - shift, have))
            notes.append(f'hunk {number} {note}')
        if block is None:
            raise ToolError(f'apply_patch: hunk {number} in {rel} matches lines {pos + 1 - shift}–{pos + len(old) - shift} only without '
                            'their indentation, and where the added lines belong is not clear from it; nothing written. '
                            + _exact_context(have))
        lines[pos:pos + len(old)] = block
        shift += len(block) - len(old)
        if pos + len(block) >= len(lines):
            ending = not hunk.no_eol_new and (ending or hunk.no_eol_old)
    after = '\n'.join(lines) + ('\n' if ending and lines else '')
    suffix = Path(rel).suffix.lower()
    if loose and (problem := syntax_problem_text(after, suffix, rel)) and not syntax_problem_text(content, suffix, rel):
        number, start, have = loose[0]
        raise ToolError(f'apply_patch: hunk {number} in {rel} matches line {start + 1} only with different whitespace, and with the '
                        f'adjusted lines the file has a syntax error ({problem}); nothing written. ' + _exact_context(have))
    return after, notes


def _exact_context(have: list[str]) -> str:
    return ('Repeat with exactly these lines (one space, "-" or "+" before each) and the added lines indented the same way:\n'
            + shown('\n'.join(' ' + line.rstrip('\r') for line in have)))


def t_apply_patch(ctx: ToolContext, a: dict) -> str:
    """Match every hunk against the planned state before writing any file."""
    planned: dict[Path, Mutation] = {}
    texts: dict[Path, str] = {}  # target -> text to show the difference to (a renamed file: its source)
    notes: dict[Path, list[str]] = {}
    renamed: dict[Path, str] = {}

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
            if source.before is None and source is target and fp.hunks and all(
                    kind == '+' for hunk in fp.hunks for kind, _ in hunk.lines):
                source = None  # a new file announced under its own name instead of /dev/null
            else:
                try:
                    existing(ctx, fp.old)
                except (PathError, ToolError) as err:
                    raise ToolError(f'apply_patch: {str(err).replace("path=", "")} Nothing written.') from None
                raise ToolError(f'apply_patch: {source.rel} is already deleted or renamed by this patch; nothing written.')
        if target is not None and target is not source and target.after is not None:
            raise ToolError(f'apply_patch: target {target.rel} already exists; nothing written. Allowed: to change it, '
                            f'"--- a/{target.rel}" with its unchanged and removed lines')
        current = source.after if source is not None else None
        owner = target if target is not None else source
        if target is None and not fp.hunks and not fp.delete and current and current.data:
            raise ToolError(f'apply_patch: {source.rel} is not empty; give deletion hunks (every line with "-"); nothing written.')
        if source is not None and source is not target:
            source.after = None
        if target is None and not fp.hunks:
            continue
        if source is not None and target is not None and source is not target:
            renamed[target.path] = source.rel
        if not fp.hunks:
            target.after = current or FileState(b'', target.before.mode if target.before else None)
            continue
        state = current or FileState(b'', target.before.mode if target.before else None)
        file = TextFile.load(owner.path, (source or owner).rel, state)
        if file.bom:
            for hunk in fp.hunks:  # git shows the mark in the first line; it stays in any case
                hunk.lines = [(kind, text.removeprefix(BOM)) for kind, text in hunk.lines]
        after, notes[owner.path] = _apply_hunks(owner.rel, file.content, fp.hunks)
        owner.sent += sum(len(text) + 2 for hunk in fp.hunks for _, text in hunk.lines)
        if target is None:
            if after:
                raise ToolError(f'apply_patch: deletion hunks in {source.rel} leave content behind; nothing written.')
            continue
        texts.setdefault(target.path, file.content)
        target.after = file.state('apply_patch', after)

    plan = [m for m in planned.values() if m.before is None or m.after is None or m.before.data != m.after.data]
    changes = commit(ctx, 'apply_patch', plan)
    out = []
    for m in planned.values():
        if m.before is None and m.after is None:
            continue
        if m.after is None:
            out.append(f'{m.rel} deleted')
        elif m not in plan:
            out.append(f'{m.rel} unchanged (removed and added lines are equal)')
        elif m.path not in texts:
            out.append(f'{m.rel} created' + (f' from {renamed[m.path]}, content unchanged' if m.path in renamed else ' (empty)'))
        elif m.before is None and m.path not in renamed:
            text = shown(decode_file(m.after.data)[0])
            out.append(new_file_summary(m.rel, text, m.path) + edit_facts(ctx, m.rel, '', text))
        else:
            before, after = texts[m.path], _lf(decode_file(m.after.data)[0]).removeprefix(BOM)
            state = f'created from {renamed[m.path]}' if m.path in renamed else 'changed'
            out.append(f'{m.rel} {state}{" (" + "; ".join(notes[m.path]) + ")" if notes.get(m.path) else ""}.'
                       f'{_note_syntax(m.path, before)}{edit_facts(ctx, m.rel, before, after)}\n{_diff(m.rel, before, after, brief=True)}')
    done = sum(m in plan for m in planned.values() if m.before is not None or m.after is not None)
    return f'Patch applied to {done} file(s).\n' + '\n'.join(out) + changes.warning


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
            return [row(n, line) for n, line in enumerate(split_lines(text), 1)
                    if any(r.search(line) for r in rx)]
    return None


def outline_entries(text: str, suffix: str, regex: bool = True) -> tuple[Optional[list[str]], str]:
    """(symbols with lines, method) without running anything: Python by AST (on a syntax error by pattern),
    other file types by pattern (``regex``); (None, '') when kcode knows no outline for the type."""
    if suffix in ('.py', '.pyi'):
        try:
            return _py_outline(text), 'Python-AST'
        except SyntaxError as err:
            return ([f'{n:>5}       {l.rstrip()}' for n, l in enumerate(split_lines(text), 1)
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
                defs[child.lineno] = 'assignment'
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
    for number, line in enumerate(split_lines(text), 1):
        if not word.search(line) or _COMMENT.match(line):
            continue
        if any(r.search(line) for r in def_rx):
            defs.append((number, 'Definition'))
        else:
            refs.append(number)
    return defs, refs


def symbol_rows(ctx: ToolContext, root: Path, name: str, glob: str = '') -> tuple[list[str], list[str], str]:
    """Definitions (file:line: text) and references (file:line) of ``name`` below ``root``: Python by AST,
    other files by pattern. With ripgrep only files containing the name are read."""
    globs = _globs(glob)
    if shutil.which('rg'):
        cmd = ['rg', '-l', '-w', '-F', '--hidden', '--glob', '!.git', '--color=never']
        for value in globs:
            cmd += ['--glob', value]
        proc = subprocess.run(cmd + ['-e', name, str(root)], capture_output=True, text=True, errors='replace',
                              cwd=ctx.ws.repo)
        files = [Path(line) for line in proc.stdout.splitlines() if line]
    else:
        files = [ctx.ws.repo / rel for rel in files_below(ctx, ctx.ws.rel(root), globs)]
    defs, refs, methods = [], [], set()
    for path in sorted(files, key=lambda p: ctx.ws.rel(p)):
        data = path.read_bytes()
        if _is_binary(data):
            continue
        text = shown(decode_file(data)[0])
        rel = ctx.ws.rel(path)
        found = _py_symbol(text, name) if path.suffix in ('.py', '.pyi') else None
        methods.add('Python-AST' if found is not None else 'patterns')
        found_defs, found_refs = found if found is not None else _regex_symbol(text, name)
        lines = split_lines(text)
        defs += [f'{rel}:{n}: ' + (lines[n - 1].strip()[:160] + ('… (full line via read_file at that line)'
                                                                  if len(lines[n - 1].strip()) > 160 else ''))
                 for n, _ in found_defs]
        refs += [f'{rel}:{n}' for n in found_refs]
    return defs, refs, ' + '.join(sorted(methods)) or 'patterns'


def t_outline(ctx: ToolContext, a: dict) -> str:
    full = existing(ctx, a['path'], reading=True)
    rel = ctx.ws.rel(full)
    text, _ = _read_text(full, rel)
    suffix = full.suffix.lower()
    total = len(split_lines(text))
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
            run.append(('eslint', f'{_q(eslint)} --no-color {js}'))  # the default format is the one all versions have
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


FAILS_FROM_2 = ('ruff', 'pyright', 'eslint', 'shellcheck')  # exit 1: findings; above: options, configuration


def t_diagnostics(ctx: ToolContext, a: dict) -> str:
    raw = a.get('paths') or []
    if raw:
        files = []
        for p in raw:
            full = existing(ctx, str(p), reading=True)
            if full.is_dir():
                base = ctx.ws.rel(full)
                files += files_below(ctx, base, [])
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
    wanted = {str(name).strip().lower() for name in a.get('checkers') or []}
    if unknown := sorted(name for name in wanted if not any(name in (known, known.split()[0]) for known, _ in checkers)
                         and not any(name == known.split(' (')[0] for known in missing)):
        raise ToolError(f'diagnostics: checkers got {unknown}; allowed for these files: '
                        + (', '.join(name for name, _ in checkers) or 'none is installed')
                        + ' – leave checkers out for all of them. Any other checker: shell(command="...")')
    for name, command in checkers:
        if wanted and not wanted & {name, name.split()[0]}:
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
        if name in FAILS_FROM_2 and result.exit_code >= 2:
            state = f'failed itself (exit {result.exit_code}), nothing said about the files'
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


def _next_page(tool: str, a: dict, *keys: str) -> str:
    """The start of the next page's call with every option of this one."""
    return f'{tool}(' + ''.join(f'{k}={a[k]!r}, ' for k in keys if a.get(k))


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
    rel, wrong = git_path(ctx, a['path']) if a.get('path') else ('', None)
    if rel:
        args += ['--', rel] if (ctx.ws.repo / rel).is_dir() else ['--follow', '--', rel]
    proc = git(ctx.ws, *args)
    if proc.returncode:
        raise git_failed(ctx, 'git_log', proc, args)
    if wrong and not proc.stdout.strip():
        raise wrong
    return _paged_git(ctx, 'git_log', proc.stdout, a.get('offset', 1), a.get('limit', 50),
                      _next_page('git_log', a, 'path', 'rev', 'grep', 'stat', 'limit'))


def t_git_show(ctx: ToolContext, a: dict) -> str:
    rev = _rev(a.get('rev') or 'HEAD')
    rel, wrong = git_path(ctx, a['path']) if a.get('path') else ('', None)
    if rel and a.get('file_content'):
        args = ['show', at_rev(ctx.ws, rev, rel)]
    else:
        args = ['show', '--no-color', '--no-ext-diff', '--no-textconv', '--format=commit %H%nAuthor: %an <%ae>%nDate: %ad%n%n%B',
                '--stat', '--patch', rev, *(['--', rel] if rel else [])]
    proc = git(ctx.ws, *args)
    if wrong and not proc.stdout.strip():
        raise wrong
    if proc.returncode:
        raise git_failed(ctx, 'git_show', proc, args)
    return _paged_git(ctx, 'git_show', proc.stdout, a.get('offset', 1), a.get('limit', 400),
                      _next_page('git_show', a, 'rev', 'path', 'file_content', 'limit'))


def t_git_blame(ctx: ToolContext, a: dict) -> str:
    full = existing(ctx, a['path'], reading=True)
    rel = ctx.ws.rel(full)
    args = ['blame', '--date=short', '-w']
    start, end = a.get('start_line'), a.get('end_line')
    if start or end:
        args += ['-L', f'{start or 1},{end or ""}']
    if a.get('rev'):
        args.append(_rev(a['rev']))
    args += ['--', rel]
    proc = git(ctx.ws, *args)
    if proc.returncode:
        raise git_failed(ctx, 'git_blame', proc, args)
    return _paged_git(ctx, 'git_blame', proc.stdout, a.get('offset', 1), a.get('limit', 200),
                      _next_page('git_blame', a, 'path', 'start_line', 'end_line', 'rev', 'limit'))
