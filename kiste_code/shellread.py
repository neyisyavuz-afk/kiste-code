"""One reading of a shell command, the way bash splits it: joined lines, quotes, comments, heredocs, operators and
the commands inside ``$(…)``, backticks, ``<(…)`` and ``${ …; }``.

Every check of a command (does it only read? must a human agree?) works on this result, none on the text itself.
Nothing is run and nothing is expanded. Where the reader is not sure how bash splits a text it stops and
``Script.unclear`` says why: such a command never counts as reading only, and the human is asked.
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Iterable, Iterator, Union


class Word(str):
    """A word as the program gets it: quotes gone; variables, globs and substitutions as they are written."""
    plain = True       # nothing quoted or expanded – only such a word can be a keyword
    inner: tuple = ()  # the scripts of its substitutions


@dataclass
class Command:
    """One simple command."""
    words: list[Word] = field(default_factory=list)
    redirects: list[tuple[str, Word]] = field(default_factory=list)  # ('>', file), ('>&', '1') …, no heredocs
    texts: list[str] = field(default_factory=list)     # its input written in the command: heredocs, <<< "…"
    inner: list['Script'] = field(default_factory=list)  # substitutions in all of these
    runs: list['Script'] = field(default_factory=list)   # texts a shell runs for it: bash -c "…", eval, bash <<EOF
    fed: bool = False  # a program that could run its texts gets them

    @property
    def written(self) -> list[str]:
        """The files its output goes to."""
        return [file for operator, file in self.redirects if '>' in operator] + (self.words[1:] if 'tee' in self.words[:2] else [])

    @property
    def unread(self) -> list[str]:
        """The texts that such a program could run: no scripts of a shell, but not harmless either."""
        return [text for text in self.texts if self.fed and text not in [run.source for run in self.runs]]


@dataclass
class Script:
    """The commands in their order, with the operators, line ends and keywords between them (``name()``: a function)."""
    parts: list[Union[Command, str]] = field(default_factory=list)
    source: str = ''   # as written; a substitution with its brackets
    unclear: str = ''  # why the reader stopped
    does: int = 0      # what its commands do with their input (see _SHELL)

    @property
    def commands(self) -> list[Command]:
        return [part for part in self.parts if isinstance(part, Command)]


class _Unclear(Exception):
    pass


_KEYWORDS = frozenset({'if', 'then', 'elif', 'else', 'fi', 'while', 'until', 'do', 'done', '{', '}', '!', 'time', 'coproc', 'esac'})
_OPERATOR = re.compile(r';;&|;;|;&|;|&&|&|\|\||\|&|\|')
_REDIRECT = re.compile(r'&>>|&>|>>|>\||>&|>|<<<|<<-|<<|<&|<>|<')
_PLAIN = re.compile(r'[^\\\'"$` \t\n;|&()<>]+')
_IN_QUOTES = re.compile(r'[^\\"$`]+')
_LIST = re.compile(r'[A-Za-z_]\w*(?:\[[^\]]*\])?\+?=', re.A)  # a=(…)
_NAME = re.compile(r'[A-Za-z_]\w*|[0-9@*#?$!-]', re.A)
_ANSI = re.compile(r"'((?:[^'\\]|\\.)*)'", re.S)
_ANSI_ESCAPE = re.compile(r'\\(?:([0-7]{1,3})|x([0-9a-fA-F]{1,2})|u([0-9a-fA-F]{1,4})|U([0-9a-fA-F]{1,8})|(.))', re.S)
_ANSI_CHARS = {'a': '\a', 'b': '\b', 'e': '\x1b', 'E': '\x1b', 'f': '\f', 'n': '\n', 'r': '\r', 't': '\t', 'v': '\v',
               '\\': '\\', "'": "'", '"': '"', '?': '?'}
_BACKTICKS = re.compile(r'`((?:[^`\\]|\\.)*)`', re.S)
_BRACKETS = re.compile(r'\\.|"(?:\\.|[^"\\])*"|\'[^\']*\'|`(?:\\.|[^`\\])*`|[()]', re.S)
_CLOSED = re.compile(r'(?:\\\n)*\)')
_DEEPEST = 40  # substitutions in substitutions


def _ansi_char(m: re.Match) -> str:
    if m[5]:
        if m[5] == 'c':
            raise _Unclear("a control character in $'…'")
        return _ANSI_CHARS.get(m[5], '\\' + m[5])
    number = int(m[1], 8) & 255 if m[1] else int(m[2] or m[3] or m[4], 16)
    if number > 0x10ffff:
        raise _Unclear("a character in $'…'")
    return chr(number)


class _Reader:
    def __init__(self, text: str, depth: int = 0):
        self.text, self.i, self.depth = text, 0, depth
        self.heredocs: list[tuple[Command, Word, bool]] = []  # announced on this line, their text comes after it
        if depth > _DEEPEST:
            raise _Unclear('nested too deeply')

    # ---- characters: a backslash before a line end is none, it joins the lines -----------------------------------
    def look(self, n: int = 1) -> str:
        while self.text.startswith('\\\n', self.i):
            self.i += 2
        out = self.text[self.i:self.i + n]
        if n > 1 and '\\' in out:
            out, i = '', self.i
            while len(out) < n and i < len(self.text):
                if self.text.startswith('\\\n', i):
                    i += 2
                else:
                    out, i = out + self.text[i], i + 1
        return out

    def take(self, n: int) -> None:
        for _ in range(n):
            self.look()
            self.i += 1

    def blanks(self, lines: bool = False) -> None:
        """Past blanks and comments (``lines``: and line ends)."""
        while (c := self.look()) in (' ', '\t', '#') or lines and c == '\n':
            if c == '#':
                end = self.text.find('\n', self.i)
                self.i = len(self.text) if end < 0 else end
            elif c == '\n' and self.heredocs:
                raise _Unclear('a heredoc in the middle of a command')
            else:
                self.i += 1

    # ---- commands ------------------------------------------------------------------------------------------------
    def read(self, script: Script, end: str = '') -> None:
        """Into ``script`` up to ``end`` (the ")" or "}" of a substitution) or the end of the text."""
        parts, opened, cases = script.parts, [], []  # opened: "(", "{", "case", or "pattern" before the next pattern
        command: Command | None = None

        def new(*words: str) -> Command:
            parts.append(made := Command([Word(w) for w in words]))
            return made
        while True:
            self.blanks()
            c = self.look()
            if not c:
                if end or opened:
                    raise _Unclear(f'no end of "{(opened or [end])[-1]}"')
                self.bodies(False)
                return
            if c == '\n':
                self.i += 1
                if not parts or parts[-1] not in ('|', '&&', '||'):
                    parts.append('\n')
                command = None
                self.bodies(bool(end))
            elif c == '}' == end and command is None and not opened:
                self.i += 1
                return
            elif opened[-1:] == ['pattern']:
                if self.pattern(cases[-1]):
                    opened[-1] = 'case'
                else:
                    opened.pop()
                    cases.pop()
                    parts.append('esac')
            elif c == '(':
                if command is None and self.look(2) == '((' and self.is_arithmetic(2):
                    self.arithmetic(new('(('), 2)
                elif command is None:
                    self.i += 1
                    opened.append('(')
                    parts.append('(')
                elif len(command.words) == 1 and command.words[0].plain and not command.redirects:
                    self.function(parts, command.words[0])
                    command = None
                else:
                    raise _Unclear('"(" after a word')
            elif c == ')':
                self.i += 1
                if opened[-1:] == ['(']:
                    opened.pop()
                    parts.append(')')
                    command = None
                elif end == ')' and not opened:
                    return
                else:
                    raise _Unclear('")" without "("')
            elif (m := _REDIRECT.match(self.look(3))) and not (c in '<>' and self.look(2)[1:] == '('):
                command = command or new()
                self.redirect(command, m[0])
            elif m := _OPERATOR.match(self.look(3)):
                self.take(len(m[0]))
                if len(m[0]) > 1 and m[0][0] == ';':
                    if opened[-1:] != ['case']:
                        raise _Unclear(f'"{m[0]}" outside of "case"')
                    opened[-1] = 'pattern'
                parts.append('|' if m[0] == '|&' else m[0])
                command = None
            else:
                word = self.word()
                if word.plain and re.fullmatch('[0-9]+', word) and self.look() in ('<', '>') and self.look(2)[1:] != '(':
                    continue  # 2>file
                if word.plain and re.fullmatch(r'\w+\[[^\]]*', word) and (command is None or all(
                        '=' in w or w in ('declare', 'typeset', 'local', 'export', 'readonly') for w in command.words)):
                    raise _Unclear('an index with blanks')
                if command is not None or not word.plain:
                    command = command or new()
                    self.add(command, word)
                elif word in _KEYWORDS:
                    if word in ('}', 'esac'):
                        if opened[-1:] != ['{' if word == '}' else 'case']:
                            raise _Unclear(f'"{word}" without its beginning')
                        if opened.pop() == 'case':
                            cases.pop()
                    elif word == '{':
                        opened.append('{')
                    elif word == 'time':
                        self.blanks()
                        while re.match(r'-[p-][ \t]', self.look(3)):
                            self.take(2)
                            self.blanks()
                    parts.append(str(word))
                elif word in ('for', 'select'):
                    command = self.loop(new(word))
                elif word == 'case':
                    cases.append(new(word))
                    opened.append('pattern')
                    self.blanks()
                    self.add(cases[-1], self.word())
                    self.blanks(lines=True)
                    if self.word() != 'in':
                        raise _Unclear('"case" without "in"')
                elif word == 'function':
                    self.blanks()
                    self.function(parts, self.word())
                elif word == '[[':
                    self.condition(new(word))
                else:
                    self.add(command := new(), word)

    @staticmethod
    def add(command: Command, word: Word) -> None:
        command.words.append(word)
        command.inner += word.inner

    def function(self, parts: list, name: Word) -> None:
        self.blanks()
        if self.look() == '(':
            self.i += 1
            self.blanks()
            if self.look() != ')':
                raise _Unclear('"(" after a word')
            self.i += 1
        if parts and isinstance(parts[-1], Command) and parts[-1].words == [name]:
            parts.pop()
        parts.append(f'{name}()')

    def loop(self, command: Command) -> Command | None:
        """After ``for``: the variable and "in", whose words follow like arguments; or ``((…))``."""
        self.blanks()
        if self.look(2) == '((' and self.is_arithmetic(2):
            self.arithmetic(command, 2)
            return None
        self.add(command, self.word())
        at = self.i
        self.blanks(lines=True)
        if re.match(r'in[ \t\n;]', self.look(3)):
            self.add(command, self.word())
            return command
        self.i = at
        return None

    def pattern(self, command: Command) -> bool:
        """The next pattern of a ``case`` up to its ")"; False: "esac"."""
        bracket = self.look() == '('
        if bracket:
            self.i += 1
        while True:
            self.blanks()
            word = self.word()
            if word == 'esac' and word.plain and not bracket:
                return False
            self.add(command, word)
            self.blanks()
            c = self.look()
            self.i += 1
            if c == ')':
                return True
            if c != '|':
                raise _Unclear('a pattern of "case"')
            bracket = True

    def condition(self, command: Command) -> None:
        """``[[ … ]]``: brackets, "<" and "|" are part of the condition."""
        before = ' '
        while True:
            c, both = self.look(), self.look(2)
            if c in ('', '#', ';') or c == '&' and both != '&&' or c == '\n' and self.heredocs:
                raise _Unclear('"[["')
            if c in ' \t\n()|&<>' and both not in ('<(', '>('):
                self.take(2 if c == '&' else 1)
                before = c
                continue
            self.add(command, word := self.word())
            if word == ']]' and word.plain and before in ' \t\n':
                return
            before = '-'

    def redirect(self, command: Command, operator: str) -> None:
        self.take(len(operator))
        self.blanks()
        word = self.word()
        if operator in ('<<', '<<-'):
            if '$' in word or '`' in word:
                raise _Unclear('the end mark of a heredoc')
            self.heredocs.append((command, word, operator == '<<-'))
            return
        command.inner += word.inner
        if operator == '<<<':
            command.texts.append(word)
        else:
            command.redirects.append((operator, word))

    def bodies(self, nested: bool) -> None:
        """The texts of the heredocs announced on the line that just ended."""
        heredocs, self.heredocs = self.heredocs, []
        for command, mark, tabs in heredocs:
            lines: list[str] = []
            while self.i < len(self.text):
                line = self.line()
                while mark.plain and (len(line) - len(line.rstrip('\\'))) % 2 and self.i < len(self.text):
                    line = line[:-1] + self.line()
                if tabs:
                    line = line.lstrip('\t')
                if line == mark:
                    break
                if nested and line.startswith(mark) and line[len(mark):len(mark) + 1] in (')', '}'):
                    raise _Unclear('the end of a heredoc in a substitution')
                lines.append(line)
            command.texts.append(body := '\n'.join(lines))
            if mark.plain:
                _Reader(body, self.depth + 1).quoted(command.inner, '')

    def line(self) -> str:
        end = self.text.find('\n', self.i)
        end = len(self.text) if end < 0 else end
        line, self.i = self.text[self.i:end], end + 1
        return line

    # ---- words ---------------------------------------------------------------------------------------------------
    def word(self) -> Word:
        text: list[str] = []
        inner: list[Script] = []
        plain = True
        while c := self.look():
            if c == '\\':
                text.append(self.text[self.i + 1:self.i + 2] or c)
                self.i += 2
            elif c == "'":
                end = self.text.find("'", self.i + 1)
                if end < 0:
                    raise _Unclear('a quote without its end')
                text.append(self.text[self.i + 1:end])
                self.i = end + 1
            elif c == '"':
                self.i += 1
                text.append(self.quoted(inner))
            elif c == '$':
                text.append(self.dollar(inner, False))
            elif c == '`':
                text.append(self.backticks(inner, ''))
            elif c in '<>' and self.look(2)[1:] == '(':
                start = self.i
                self.take(2)
                text.append(self.nested(')', start, inner))
            elif c == '(' and plain and _LIST.fullmatch(''.join(text)):
                with self.deeper():
                    text.append(self.items(inner))
            elif m := _PLAIN.match(self.text, self.i):
                text.append(m[0])
                self.i = m.end()
                continue
            else:
                break
            plain = False
        if not text:
            raise _Unclear('no word where one belongs')
        word = Word(''.join(text))
        word.plain, word.inner = plain, tuple(inner)
        return word

    def items(self, inner: list[Script]) -> str:
        """The list of ``a=(…)``."""
        self.i += 1
        words = []
        while True:
            self.blanks(lines=True)
            if self.look() == ')':
                self.i += 1
                return f'({" ".join(words)})'
            words.append(word := self.word())
            inner += word.inner

    def quoted(self, inner: list[Script], end: str = '"') -> str:
        """The rest of a text in double quotes (``end`` '': of a heredoc)."""
        out = []
        while c := self.look():
            if c == end:
                self.i += 1
                return ''.join(out)
            if c == '\\':
                char = self.text[self.i + 1:self.i + 2]
                out.append(char if char and char in '$`\\' + end else c + char)
                self.i += 2
            elif c == '$':
                out.append(self.dollar(inner, True))
            elif c == '`':
                out.append(self.backticks(inner, end or 'heredoc'))
            else:
                m = _IN_QUOTES.match(self.text, self.i)
                out.append(m[0] if m else c)  # c: a '"' in a heredoc
                self.i = m.end() if m else self.i + 1
        if end:
            raise _Unclear('a quote without its end')
        return ''.join(out)

    def dollar(self, inner: list[Script], quoted: bool) -> str:
        """An expansion or substitution, as written."""
        with self.deeper():
            return self.expansion(inner, quoted)

    @contextmanager
    def deeper(self) -> Iterator[None]:
        if self.depth >= _DEEPEST:
            raise _Unclear('nested too deeply')
        self.depth += 1
        yield
        self.depth -= 1

    def expansion(self, inner: list[Script], quoted: bool) -> str:
        start, ahead = self.i, self.look(3)
        if ahead == '$((' and self.is_arithmetic(3):
            self.arithmetic(Command(inner=inner), 3)
        elif ahead[:2] == '$(':
            self.take(2)
            return self.nested(')', start, inner)
        elif ahead[:2] == '${' and ahead[2:] in (' ', '\t', '\n', '|'):
            self.take(3 if ahead[2] == '|' else 2)
            return self.nested('}', start, inner)
        elif ahead[:2] == '${':
            self.take(2)
            self.parameter(inner, quoted)
        elif ahead[:2] == "$'" and not quoted:
            self.take(1)
            self.look()
            m = _ANSI.match(self.text, self.i)
            if not m:
                raise _Unclear('a quote without its end')
            self.i = m.end()
            return _ANSI_ESCAPE.sub(_ansi_char, m[1]).split('\0')[0]  # $'\0' is empty: a text ends there
        elif ahead[:2] == '$"' and not quoted:
            self.take(2)
            return self.quoted(inner)
        elif ahead[:2] == '$[':
            raise _Unclear('"$["')
        else:
            self.take(1)
            self.look()
            if m := _NAME.match(self.text, self.i):
                self.i = m.end()
        return self.text[start:self.i]

    def parameter(self, inner: list[Script], quoted: bool) -> None:
        """The rest of ``${name…}``."""
        while c := self.look():
            if c == '}':
                self.i += 1
                return
            if c == '\\':
                self.i += 2
            elif c == "'":  # in double quotes a character or a quote, depending on what stands before it
                m = re.compile(r"'[^'}\"`$\\]*'" if quoted else r"'[^']*'").match(self.text, self.i)
                if not m:
                    raise _Unclear('a quote in "${…}"')
                self.i = m.end()
            elif c == '"':
                self.i += 1
                self.quoted(inner)
            elif c == '$':
                self.dollar(inner, quoted)
            elif c == '`':
                self.backticks(inner, '"' if quoted else '')
            elif c in '<>' and self.look(2)[1:] == '(':
                raise _Unclear('"<(" in "${…}"')
            else:
                self.i += 1
        raise _Unclear('no end of "${"')

    def nested(self, end: str, start: int, inner: list[Script]) -> str:
        """The script of a substitution that began at ``start``; returns it as written."""
        two = self.look() == '('  # of "$((" bash counts the brackets first, also those in comments and heredocs
        waiting, self.heredocs, at = self.heredocs, [], self.i
        inner.append(script := Script())
        with self.deeper():
            self.read(script, end)
        if self.heredocs or waiting and '\n' in self.text[at:self.i].replace('\\\n', ''):
            raise _Unclear('a heredoc across a substitution')
        if two and end == ')' and self.closing(at) != self.i:
            raise _Unclear('no end of "(("')
        self.heredocs = waiting
        script.source = self.text[start:self.i]
        return script.source

    def backticks(self, inner: list[Script], within: str) -> str:
        m = _BACKTICKS.match(self.text, self.i)
        if not m or within == 'heredoc' and '\\"' in m[1]:
            raise _Unclear('"`"')
        self.i = m.end()
        text = re.sub(r'\\(["$`\\\n])', lambda e: '' if e[1] == '\n' else e[0] if e[1] == '"' and not within else e[1], m[1])
        inner.append(script := Script(source=m[0]))
        _Reader(text, self.depth + 1).read(script)
        return m[0]

    def is_arithmetic(self, n: int) -> bool:
        """Whether the "((" ahead (``n`` characters with it) ends with "))" – else these are two brackets."""
        i = self.i
        self.take(n)
        i, self.i = self.i, i
        return bool(_CLOSED.match(self.text, self.closing(i)))

    def closing(self, i: int) -> int:
        """The place after the ")" that closes a "(" before ``i``, counting brackets outside of quotes."""
        depth = 0
        for m in _BRACKETS.finditer(self.text, i):
            if m[0] == ')' and not depth:
                return m.end()
            depth += (m[0] == '(') - (m[0] == ')')
        raise _Unclear('no end of "(("')

    def arithmetic(self, command: Command, n: int) -> None:
        self.take(n)
        start, depth = self.i, 0
        while c := self.look():
            if c == ')' and not depth:
                command.words.append(Word(self.text[start:self.i]))
                if self.look(2) != '))':
                    raise _Unclear('no end of "(("')
                self.take(2)
                return
            if c == '$':
                self.dollar(command.inner, True)
            elif c == '`':
                self.backticks(command.inner, '"')
            elif c == '"':
                self.i += 1
                self.quoted(command.inner)
            elif c in "'\\":
                raise _Unclear('a quote in "((…))"')
            else:
                depth += (c == '(') - (c == ')')
                self.i += 1
        raise _Unclear('no end of "(("')


# ---- programs -----------------------------------------------------------------------------------------------------
SHELLS = ('bash', 'sh', 'dash', 'zsh', 'ksh')
_INTERPRETER = re.compile(r'(?:.*/)?(?:python[\d.]*|perl|ruby|node|php)', re.S)
_SSH = 'BbcDEeFIiJLlmOopQRSWw'  # its options that take a separate value
_TAKES_DATA = re.compile(r'psql|mysql|mariadb|sqlite3|redis-cli|mongosh?|cat|tee|jq|awk|sed|sort|wc|tar|gzip|crontab')
# Words before the program proper: wrappers, with the letters of their options that take a separate value.
_WRAPPERS = {'sudo': 'ugpCThrtRD', 'doas': 'uC', 'command': '', 'builtin': '', 'nice': 'n', 'ionice': 'cn', 'time': 'fo',
             'nohup': '', 'exec': 'a', 'env': 'uCS', 'timeout': 'sk', 'stdbuf': 'ioe', 'setsid': '', 'flock': 'wE',
             'chrt': 'TPD', 'taskset': '', 'unbuffer': ''}


def name_of(word: str) -> str:
    """The program a first word names: ``/bin/rm`` is ``rm``; a relative path stays a program of its own."""
    return word.rsplit('/', 1)[-1] if word.startswith('/') else word


def skip_options(words: list[str], valued: str) -> list[str]:
    """``words`` after leading options (``-n 5``, ``-k1``, ``--signal=TERM``, ``--``)."""
    while words and words[0].startswith('-') and words[0] != '-':
        option, words = words[0], words[1:]
        if option == '--':
            break
        if valued and re.fullmatch(rf'-\w*[{valued}]', option):
            words = words[1:]
    return words


def _behind(words: list[str]) -> list[str] | None:
    """What follows an assignment or a wrapper; None: ``words`` begin with the program proper."""
    name = name_of(words[0]) if words else ''
    if re.match(r'\w+\+?=', name):
        return words[1:]
    if name not in _WRAPPERS or name == 'command' and re.match('-p?[vV]', ''.join(words[1:2])):  # command -v only looks
        return None
    words = skip_options(words[1:], _WRAPPERS[name])
    return words[1:] if name in ('timeout', 'flock', 'chrt', 'taskset') else words  # the duration, the file …


def program(words: list[str]) -> list[str]:
    """``words`` from the program proper on: without wrappers (``timeout 5``, ``sudo``) and assignments."""
    while (behind := _behind(words)) is not None:
        words = behind
    return [name_of(words[0]), *words[1:]] if words else []


def started(words: list[str]) -> Iterator[list[str]]:
    """Every program the words start, each with its arguments: wrappers, the program proper and what ``xargs`` or
    every ``-exec`` of ``find`` starts."""
    while words:
        name, behind = name_of(words[0]), _behind(words)
        if behind is None or name in _WRAPPERS:
            yield [name, *words[1:]]
        if behind is None and name == 'xargs':
            behind = skip_options(words[1:], 'nIPLdsEa')
        elif behind is None and name == 'find':
            for i, word in enumerate(words):
                if word in ('-exec', '-execdir', '-ok', '-okdir'):
                    yield from started(words[i + 1:])
        words = behind or []


def _told(name: str, args: list[str]) -> tuple[str, str]:
    """(the text, the file) that a shell, ``eval``, ``ssh`` or an interpreter is told to run; ('', ''): it runs its input."""
    if name == 'eval':
        return ' '.join(args), ''
    if name == 'ssh':
        host, *rest = skip_options(args, _SSH) or ['']
        rest = skip_options(rest, _SSH)
        if host.startswith('$') and re.fullmatch(r'\$[\w{]\S*|[^\s@]+@[^\s@]+', ''.join(rest[:1])):  # ssh $OPTIONS user@host
            rest = skip_options(rest[1:], _SSH)
        return ' '.join(rest), ''
    if name == 'su':
        return next((text for option, text in zip(args, args[1:]) if option in ('-c', '--command')), ''), ''
    rest = skip_options(args, 'oO' if name in SHELLS else 'WX')
    options = args[:len(args) - len(rest)]
    if name in SHELLS and any(re.fullmatch(r'-\w*c', w) for w in options):
        return ''.join(rest[:1]), ''
    if any(re.fullmatch(r'-\w*[sn]' if name in SHELLS else r'-\w*[ceEpr]|--eval|--print', w) for w in options):
        return '', ''  # bash -n only looks at a file
    return '', '' if re.match('-$|/dev/', ''.join(rest[:1])) else ''.join(rest[:1])


def _shell_texts(words: list[str]) -> list[str]:
    """The texts ``bash -c``, ``eval`` and ``ssh`` run."""
    return [text for name, *args in started(words) if name in (*SHELLS, 'eval', 'ssh') and (text := _told(name, args)[0])]


# What a program does with a text it gets: a shell runs it, its first line decides (./x.sh), another program could run
# it (python), or neither.
_SHELL, _FILE, _COULD, _NOTHING = 3, 2, 1, 0


def _place(word: str) -> str:
    """A file by its name, a variable as ``$x``."""
    return re.sub(r'\$\{(\w+)\}', r'$\1', word).rsplit('/', 1)[-1]


def _does(words: list[str]) -> tuple[int, int, str, dict[str, int]]:
    """(what the command does with its input, with a text among its words, the text whose commands get the input, what it
    does with files)"""
    own = {len(words) - len(each) for each in started(words)}  # else for another one: docker exec x bash …
    fed, given, files = _NOTHING, _NOTHING, {_place(words[i]): _FILE for i in own}
    into_words = False  # xargs makes words of its input
    behind = words[words.index('exec', 1) + 1:] if 'exec' in words[1:] else []  # docker exec x …, kubectl exec x -- …
    by_path = {*own, len(words) - len(skip_options(skip_options(behind, 'uewnc')[1:], 'uewnc'))}  # also $DIR/bin/bash
    for i, word in enumerate(words):
        name, args = word.rsplit('/', 1)[-1] if i in by_path else name_of(word), words[i + 1:]
        shell = name in (*SHELLS, 'ssh', 'su') or i in own and name in ('eval', 'source', '.')
        if name == 'uv' and args[:1] == ['run'] and ('-' in args or re.search(r'\.py$', ''.join(skip_options(args[1:], 'p')[:1]))):
            args = ['-'] if '-' in args else args[1:]
        elif name == 'xargs':
            fed, into_words = max(fed, _COULD), True
            continue
        elif not shell and not _INTERPRETER.fullmatch(word):
            if i in own and word.startswith('$'):  # could be anything: SSH="ssh host"; $SSH <<E
                fed = max(fed, _COULD)
                for file in [] if re.search(r'/[\w.-]+$', word) else [w for w in args if not w.startswith('-')][:1]:
                    files.setdefault(_place(file), _COULD)  # $PYTHON x.py, but not $DIR/tool x
            continue
        level = _SHELL if shell else _COULD
        text, file = _told(name, args)
        if text:
            if (name == 'ssh' and skip_options(args, _SSH)[0].startswith('$') and re.fullmatch(r'[\w.-]+', text)
                    and not _TAKES_DATA.fullmatch(text)):  # ssh $OPTIONS server <<E, or a program on $HOST
                fed = max(fed, _COULD)
            return _SHELL if into_words else fed, _SHELL, text, files
        if file and not re.match(r'<\(|\$\(|`', file):  # its arguments and its input are its own
            files[_place(file)] = level if i in own else _COULD
        else:
            fed, given = max(fed, level), max(given, level)
    return fed, given, '', files


_CLOSING = ('}', ')', 'done', 'fi', 'esac')
_OTHER = re.compile(r'#!(?!.*\b(?:ba|z|da|k)?sh\b)')  # the first line of a script that is none of a shell


@dataclass
class _Block:
    """``{ … }``, ``( … )``, ``while … done`` – seen from its end on."""
    out: int = _NOTHING   # what happens to its output
    does: int = _NOTHING  # what it does with its input
    behind: Command | None = None  # the redirections after it


def _find_run_texts(script: Script, depth: int, out: int = _NOTHING, uses: dict[str, int] | None = None) -> str:
    """Reads the texts that a shell runs as scripts of their own; returns why one of them is unclear. From the end to the
    beginning, because what comes later decides: about the output of a command (``out``: of the whole script), the value
    of a variable and a file that is written (``uses``)."""
    unclear = script.unclear
    if depth >= _DEEPEST:
        return unclear or 'nested too deeply'
    uses = {} if uses is None else uses

    def use(places: Iterable[str]) -> int:
        return max((uses.get(_place(place), _NOTHING) for place in places), default=_NOTHING)

    def note(place: str, level: int) -> None:
        uses[place] = max(uses.get(place, _NOTHING), level)
    parts, blocks, behind = list(script.parts), [_Block(out)], None
    right, piped = _NOTHING, False  # right: what the next command or block does with its input
    while parts:
        part = parts.pop()
        if isinstance(part, Command) and not part.words and parts and parts[-1] in _CLOSING:
            behind = part
            continue
        to = right if piped else blocks[-1].out
        piped, block = part == '|', None
        if isinstance(part, str):
            if part in _CLOSING:
                blocks.append(_Block(max(to, use(behind.written) if behind else to), behind=behind))
                behind = None
            elif part in ('{', '(', 'while', 'until', 'if') and len(blocks) > 1:
                block = blocks.pop()
        elif part.words[:1] in (['for'], ['select'], ['case']) and len(blocks) > 1:
            block = blocks.pop()
        if block:
            right = max(block.does, block.out)
            blocks[-1].does = max(blocks[-1].does, right)
            parts += [block.behind, '|'] if block.behind else []  # { bash; } <<E is <<E | { bash; }
        if isinstance(part, str):
            continue
        fed, given, own, files = _does(part.words)
        printed = to if _SHELL in (fed, given) else _NOTHING  # by the texts it runs; in "cat <<E | bash" bash prints it
        first = ''.join(program(part.words)[:1])
        sets = first in ('read', 'mapfile', 'readarray', 'for', 'select')
        goes = max(to, use(part.written), use('$' + re.match(r'\w*', w)[0] for w in part.words if sets or '=' in w))
        given = max(given, goes)
        for inner in part.inner:  # $(…) as the program itself is run like the text of eval
            unclear = _find_run_texts(inner, depth, _SHELL if inner.source == first else given, uses) or unclear
        for text in [*part.words, *part.texts]:
            for name in re.findall(r'\$\{?(\w+)', text):
                note('$' + name, _SHELL if text == first and '/' not in text else given)
        for place, level in files.items():
            note(place, level)
        known, texts = tuple(inner.source for inner in part.inner), _shell_texts(part.words)
        part.runs = [_read(text, depth + 1, printed, known, uses) for text in texts]
        if own:  # ssh host "psql" <<E: the input is that of psql
            its = part.runs[texts.index(own)] if own in texts else _read(own, depth + 1, printed, known, uses)
            fed = _SHELL if its.unclear else max(fed, its.does)
        fed = max(fed, goes)
        for word in part.words if to == _SHELL else ():  # cat x.sh | bash
            note(_place(word), to)
        for operator, file in part.redirects:
            if operator == '<':
                note(_place(file), fed)
        part.fed = fed > _NOTHING
        part.runs += [_read(text, depth + 1, printed, known, uses) for text in part.texts
                      if fed == _SHELL or fed == _FILE and not _OTHER.match(text)]
        unclear = next((run.unclear for run in part.runs if run.unclear), unclear)
        blocks[-1].does = max(blocks[-1].does, fed)
        right = max(fed, right) if block else fed
    script.does = blocks[0].does
    return unclear


def _read(text: str, depth: int, out: int = _NOTHING, known: tuple = (), uses: dict[str, int] | None = None) -> Script:
    script = Script(source=text)
    try:
        _Reader(text, depth).read(script)
    except _Unclear as why:
        script.unclear = str(why)  # a rough split still shows what the text names, for the question and the hard list
        script.parts += [Command(words) for part in re.split(r'[;|&()`\n]', text)
                         if (words := [Word(w.strip('"\'')) for w in part.split() if w not in _KEYWORDS])]
    for command in script.commands:  # what the outer shell has expanded belongs to its command
        command.inner = [inner for inner in command.inner if inner.source not in known]
    script.unclear = _find_run_texts(script, depth, out, uses)
    return script


@lru_cache(maxsize=32)
def read(command: str) -> Script:
    return _read(command, 0)


def every(script: Script) -> Iterator[Command]:
    """All commands, also those in substitutions and in the texts a shell runs."""
    for command in script.commands:
        for inner in command.inner:
            yield from every(inner)
        yield command
        for run in command.runs:
            yield from every(run)
