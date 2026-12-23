"""Replacing text that a model quotes imprecisely, without guessing.

Pure functions on text, used by edit_file, multi_edit and apply_patch:

* ``decode_file``/``encode_file``: a file keeps its encoding (UTF-8, Windows-1252, UTF-16 …) byte for byte
  outside the edited place.
* ``replace_lines``: the new lines instead of file lines that equal the quoted old lines up to blanks. Lines the
  edit does not change keep the file's own text; the indentation of changed lines is translated from what the
  model wrote to what the file has (other depth, other step, tabs instead of blanks). When the quoted lines do
  not show where a new line belongs, the answer is None and the caller refuses: never a guess.
* ``strip_line_numbers``: the ``   12| `` prefixes of read_file that a model copied into its text.
"""
from __future__ import annotations

import difflib
import math
import re
from collections import Counter
from typing import Callable, Optional

BOM = '\ufeff'
_SURROGATE = re.compile('[\udc80-\udcff]')
_NUMBERED = re.compile(r'^[ \t]*(\d{1,7})\|(?: |$)')
_NUMBERED_ANY = re.compile(r'^[ \t]*(\d{1,7})(?:\|(?: |$)|\t|→)')  # also "12<tab>text", as "cat -n" and other harnesses show it


# ---- encodings ---------------------------------------------------------------------------------
def decode_file(data: bytes) -> tuple[str, str]:
    """(text, encoding) so that ``encode_file`` gives the same bytes back. A file that is mostly UTF-8 with some
    broken bytes stays UTF-8 (the bytes survive as surrogates, see ``shown``); else Windows-1252 or Latin-1."""
    if data[:2] in (b'\xff\xfe', b'\xfe\xff') and len(data) % 2 == 0:
        name = 'utf-16-le' if data[:1] == b'\xff' else 'utf-16-be'
        try:
            return data.decode(name), name
        except UnicodeDecodeError:
            pass
    text = data.decode('utf-8', 'surrogateescape')
    broken = len(_SURROGATE.findall(text))
    if not broken or sum(c > '\x7f' for c in text) - broken >= broken:
        return text, 'utf-8'
    for name in ('cp1252', 'latin-1'):
        try:
            return data.decode(name), name
        except UnicodeDecodeError:
            continue
    raise AssertionError('latin-1 decodes every byte')


def encode_file(text: str, encoding: str) -> bytes:
    """Raises UnicodeEncodeError when the encoding has no such character."""
    return text.encode(encoding, 'surrogateescape' if encoding == 'utf-8' else 'strict')


def shown(text: str) -> str:
    """Text for the model: bytes that are no UTF-8 as U+FFFD."""
    return _SURROGATE.sub('\ufffd', text)


# ---- line numbers copied from read_file ----------------------------------------------------------
def strip_line_numbers(text: str, strict: bool = False) -> Optional[str]:
    """``text`` without read_file's line number prefixes when every non-blank line has one and the numbers go up
    one by one; else None. ``strict`` (text that did not have to match the file): only read_file's own format, and
    of a single line only with its padding."""
    lines = text.split('\n')
    found = [(_NUMBERED if strict else _NUMBERED_ANY).match(line) for line in lines]
    numbers = [int(m.group(1)) for m in found if m]
    if not numbers or any(line.strip() and not m for line, m in zip(lines, found)):
        return None
    if any(b != a + 1 for a, b in zip(numbers, numbers[1:])):
        return None
    if strict and len(numbers) < 2 and not re.match(r'(?=.{5}\| )[ ]*\d+\| ', text):
        return None
    return '\n'.join(line[m.end():] if m else line for line, m in zip(lines, found))


def strip_some_line_numbers(text: str, strict: bool = False) -> str:
    """The new text beside a numbered old text: numbered lines lose the prefix, lines the model added stay."""
    return '\n'.join((_NUMBERED if strict else _NUMBERED_ANY).sub('', line, count=1) for line in text.split('\n'))


def has_numbered_lines(content: str) -> bool:
    """The file has lines like "12<tab>text" itself (a table): in a quote they are its text, not line numbers."""
    return any(_NUMBERED_ANY.match(line) for line in content.split('\n'))


# ---- indentation ---------------------------------------------------------------------------------
def indent_of(line: str) -> str:
    return line[:len(line) - len(line.lstrip(' \t'))]


def indent_unit(lines: list[str]) -> str:
    """One indentation step of a file: a tab, or the most frequent step in blanks (default 4)."""
    leads = [indent_of(line) for line in lines if line.strip()]
    if sum(lead.startswith('\t') for lead in leads) > sum(lead.startswith(' ') for lead in leads):
        return '\t'
    steps = Counter(len(b) - len(a) for a, b in zip(leads, leads[1:]) if 1 < len(b) - len(a) <= 8)
    return ' ' * (min(steps, key=lambda n: (-steps[n], n)) if steps else 4)


def _same_depth(known: dict[str, str], unit: str) -> bool:
    """The quote stands as deep as the file, only with blanks for its tabs (or tabs for its blanks)."""
    other = ' ' if unit == '\t' else '\t'
    if not any(known) or any(quoted.strip(other) or file.strip(unit[0]) for quoted, file in known.items()):
        return False
    return any(all(quoted == other * step * (len(file) // len(unit)) and len(file) % len(unit) == 0 for quoted, file in known.items())
               for step in ((1,) if other == '\t' else (2, 3, 4, 8) if '' in known else (4, 8)))


def _translate(pairs: list[tuple[str, str]], wanted: set[str], unit: str) -> Callable[[str], Optional[str]]:
    """How the indentation of the quoted lines maps to the file's: (quoted, file) ``pairs`` of the same lines,
    ``wanted``: indentations of the new lines. Returns quoted -> file (None = not known)."""
    known: dict[str, str] = {}
    for quoted, have in pairs:
        if known.setdefault(quoted, have) != have:  # the quote lost its indentation: it tells nothing
            return lambda lead: None
    if not known or all(quoted == have for quoted, have in known.items()):
        return lambda lead: lead
    own = {lead for lead in wanted if lead and not lead.strip(unit[0])} if _same_depth(known, unit) else set()
    if own:  # quoted with blanks, the new lines written with the file's tabs (or the other way round)
        rest = _translate(pairs, wanted - own, unit)
        return lambda lead: lead if lead in own else rest(lead)
    base = min(known, key=len)
    have = known[base]
    leads = [*known, *wanted]
    step = math.gcd(*(len(lead) - len(base) for lead in leads))

    def cut(text: str, tail: str) -> Optional[str]:
        return text[:len(text) - len(tail)] if text.endswith(tail) else None

    def shift(lead: str) -> Optional[str]:  # the same step, only further in or out
        if not lead.startswith(base):
            return cut(have, base[len(lead):]) if base.startswith(lead) else None
        more = lead[len(base):]
        return None if unit == '\t' and ' ' in more or unit != '\t' and '\t' in more else have + more

    def scale(lead: str) -> Optional[str]:  # another step (2 instead of 4 blanks, blanks instead of tabs)
        if step not in (1, 2, 4, 8, len(unit)) or step == 1 and '\t' not in ''.join(leads):
            return None  # no indentation step, e.g. arguments aligned under a bracket
        level = (len(lead) - len(base)) // step
        return have + unit * level if level >= 0 else cut(have, unit * -level)

    levels = len({len(quoted) for quoted in known}) > 1  # the quote itself shows the step
    for rule in ((shift, scale) if levels else (scale, shift)):
        if all(rule(quoted) == file for quoted, file in known.items()) and all(rule(w) is not None for w in wanted):
            return rule
    return known.get


def _written_as(have: list[str], old: list[str], new: list[str], ops: list, fresh: set[str]) -> str:
    """Whose indentation the new lines have: the 'quote''s, the 'file''s (the model quoted loosely, but wrote the new
    lines right) or '' when they do not show it."""
    quote, file = ({indent_of(line) for line in lines if line.strip()} for lines in (old, have))
    kept = [i for tag, i1, i2, _, _ in ops if tag == 'equal' for i in range(i1, i2) if old[i].strip()]
    if (any(indent_of(old[i]) != indent_of(have[i]) for i in kept) or fresh & (quote - file)
            or [line.strip() for line in old] == [line.strip() for line in new]):
        return 'quote'
    return 'file' if fresh & (file - quote) else ''


def _blanks_after(line: str) -> str:
    line = line.removesuffix('\r')
    return line[len(line.rstrip()):]


def replace_lines(have: list[str], old: list[str], new: list[str], unit: str) -> Optional[list[str]]:
    """``new`` in place of the file lines ``have``, which equal ``old`` line by line up to blanks (and typographic
    characters). None when the place of a changed line is not clear from the quoted lines."""
    ops = difflib.SequenceMatcher(None, [line.rstrip() for line in old], [line.rstrip() for line in new], autojunk=False).get_opcodes()
    fresh = {indent_of(new[j]) for tag, _, _, j1, j2 in ops if tag != 'equal' for j in range(j1, j2) if new[j].strip()}
    lead_of = _translate([(indent_of(o), indent_of(h)) for o, h in zip(old, have) if o.strip()], fresh, unit)
    written = _written_as(have, old, new, ops, fresh)
    if written == 'file' and all(not lead.strip(unit[0]) and len(lead) % len(unit) == 0 for lead in fresh):
        lead_of = str  # as they are
    ends = '\r' if have and have[0].endswith('\r') else ''  # a line of a file with mixed line ends
    out: list[str] = []
    for tag, i1, i2, j1, j2 in ops:
        if tag == 'equal':
            for quoted, line, wanted in zip(old[i1:i2], have[i1:i2], new[j1:j2]):
                if _blanks_after(quoted) == _blanks_after(line) != _blanks_after(wanted):  # only these are changed
                    line = line.rstrip() + _blanks_after(wanted) + ('\r' if line.endswith('\r') else '')
                out.append(line)
            continue
        for k, line in enumerate(new[j1:j2]):
            twin = i1 + k if i2 - i1 == j2 - j1 else None  # replaced one by one: the line at the same place
            end = (('\r' if have[twin].endswith('\r') else '') if twin is not None else ends)
            if not line.strip():
                out.append(line.strip(' \t') + end)
                continue
            lead = indent_of(line)
            same = indent_of(have[twin]) if twin is not None and old[twin].strip() else None
            target = lead_of(lead)
            if written != 'file' and same is not None and lead == indent_of(old[twin]):
                target = same
            elif target is None and lead == same:
                target = same
            elif not written and target != lead and any(indent_of(line) == lead for line in have if line.strip()):
                return None  # the quote's or the file's indentation: both make sense
            if target is None:
                return None
            out.append(target + line[len(lead):] + end)
    return out


# ---- a match inside a longer word or number --------------------------------------------------------
def cut_words(content: str, old: str, starts: list[int]) -> list[tuple[int, str]]:
    """(offset, whole word) of the matches of ``old`` that begin or end inside a longer word or number."""
    out = []
    for start in starts:
        end = start + len(old)
        a, b = start, end
        if old[:1].isalnum() or old[:1] == '_':
            while a and (content[a - 1].isalnum() or content[a - 1] == '_'):
                a -= 1
        if old[-1:].isalnum() or old[-1:] == '_':
            while b < len(content) and (content[b].isalnum() or content[b] == '_'):
                b += 1
        if a < start or b > end:
            out.append((start, re.sub(r'\s+', ' ', content[a:b]).strip()[-60:]))
    return out
