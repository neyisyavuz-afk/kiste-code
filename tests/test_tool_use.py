"""The tools as small local models use them: imprecise quotes, other key names, other paths, other encodings.

Three promises, each checked on the bytes of a small project in several languages:

* a clear intention works, and nothing but the intended place changes;
* an ambiguous one is refused and nothing changes;
* the refusal names the valid call: the tests take it from the message and run it.
"""
import json
import re
import shutil
import subprocess
import sys
import textwrap
import time

import pytest

from kiste_code.config import Config
from kiste_code.finalcheck import run_checks
from kiste_code.notepad import Notepad
from kiste_code.procs import ProcessManager
from kiste_code.sandbox import Shell, Workspace
from kiste_code.storage import OutputStore
from kiste_code.tools import INDENT_NOTE, PARAM_HINTS, RunFacts, ToolContext, ToolError, apply_edit, build_registry

from conftest import PYTEST, call, git, step

ORDERS = '''"""Orders."""
import json


class Order:
    def __init__(self, items):
        self.items = items

    def total(self):
        s = 0
        for i in self.items:
            if i["qty"] > 0:
                s += i["price"] * i["qty"]
            else:
                continue
        return s

    def tax(self):
        return self.total() * 0.19


def load(path):
    with open(path) as fh:
        return Order(json.load(fh))
'''
FILES = {
    'app/__init__.py': b'',
    'app/orders.py': ORDERS.encode(),
    'app/dup.py': b'def a():\n    x = 1\n    return None\n\n\ndef b():\n    x = 1\n    return None\n',
    'web/cart.js': b'export function total(items) {\n\tlet s = 0;\n\tfor (const i of items) {\n\t\ts += i.price * i.qty;\n\t}\n'
                   b'\treturn s;\n}\n',
    'web/a.ts': b'export const a = 1;\n',
    'web/b.tsx': b'export const b = 1;\n',
    'src/Main.java': 'public class Main {\r\n    static void main() {\r\n        print("Grüße");\r\n    }\r\n}\r\n'.encode(),
    'deploy.yaml': b'services:\n  web:\n    image: a\n    ports:\n      - 80\n  db:\n    image: b\n    ports:\n      - 5432\n',
    'Makefile': b'all: build\n\nbuild:\n\techo build\n\ttouch out\n',
    'legacy.php': '<?php\n// Größe\n$title = "Übersicht";\necho $title;\n'.encode('latin-1'),
    'bom.py': b'\xef\xbb\xbfx = 1\ny = 2\n',
    'bom.json': b'\xef\xbb\xbf{"a": 1}\n',
    'wide.txt': 'eins\r\nzwei ü\r\n'.encode('utf-16'),
    'form.py': 'a = 1\n\x0c\nb = 2\nc = "x\u2028y"\nd = 3\n'.encode(),
    'mixed.txt': b'one\r\ntwo\nthree\r\nfour\n',
    'notes.md': '# Übersicht\n\nDie „Größe“ – siehe Anhang…\nZweite Zeile “x”\n'.encode(),
    'query.sql': b'-- old comment\nSELECT 1;\n-- end\nSELECT 2;\n',
    'noeol.txt': b'a\nb',
    'logo.png': b'\x89PNG\r\n\x1a\n\0\0\0\rIHDR' + bytes(range(256)),
    'tests/test_orders.py': b'from app.orders import Order\n\n\ndef test_empty():\n    assert Order([]).total() == 0\n\n\n'
                            b'class TestTax:\n    def test_none(self):\n        assert Order([]).tax() == 0\n',
    'conftest.py': b'',
}


class Box:
    """A project, the tools and a view of which bytes a call changed."""

    def __init__(self, tmp_path, files=FILES, **cfg):
        self.repo = (tmp_path / 'shop').resolve()
        self.repo.mkdir()
        for rel, data in files.items():
            self.put(rel, data)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'add', '-A')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'start')
        self.cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q', **cfg)
        ws = Workspace(self.repo)
        shell = Shell(ws, 'none')
        self.ctx = ToolContext(ws, shell, OutputStore(tmp_path / 'run'), Notepad(), RunFacts(), cfg=self.cfg,
                               test_command=self.cfg.test_command, procs=ProcessManager(shell, tmp_path / 'run'))
        self.registry = build_registry(self.cfg)

    def put(self, rel, data):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def bytes(self, rel):
        return (self.repo / rel).read_bytes()

    def files(self):
        return {str(p.relative_to(self.repo)): p.read_bytes() for p in self.repo.rglob('*')
                if p.is_file() and not {'.git', '__pycache__', '.pytest_cache', '.mypy_cache'} & set(p.parts)}

    def raw(self, name, arguments):
        tool, clean = self.registry.parse(name, arguments)
        return tool.handler(self.ctx, clean) + ''.join(f'\n[Read: {n}]' for n in self.registry.last_notes)

    def run(self, name, **args):
        return self.raw(name, json.dumps(args))

    def refused(self, name, **args):
        """The refusal; nothing may have changed."""
        before = self.files()
        with pytest.raises((ToolError, ValueError)) as err:
            self.run(name, **args)
        assert self.files() == before
        return str(err.value)

    def changes(self, name, **args):
        """(answer, {file: new bytes}) of a call that must work."""
        before = self.files()
        answer = self.run(name, **args)
        after = self.files()
        return answer, {rel: after.get(rel) for rel in {*before, *after} if before.get(rel) != after.get(rel)}


@pytest.fixture
def box(tmp_path):
    b = Box(tmp_path)
    yield b
    b.ctx.procs.stop_all()


def swapped(rel, old, new):
    """The file with exactly this one place changed."""
    data, old, new = FILES[rel], *(t if isinstance(t, bytes) else t.encode() for t in (old, new))
    assert data.count(old) == 1
    return {rel: data.replace(old, new)}


# ---- edit_file: a clear quote works ------------------------------------------------------------------------
LOOP = 'for i in self.items:\n    if i["qty"] > 0:\n        s += i["price"] * i["qty"]'
QUOTES = {
    'indentation lost at the start': (
        'app/orders.py', 'if i["qty"] > 0:\n    s += i["price"] * i["qty"]\nelse:\n    continue',
        'if i["qty"] > 0:\n    s += i["price"] * i["qty"]\n    n += 1\nelse:\n    continue',
        '                s += i["price"] * i["qty"]\n', '                s += i["price"] * i["qty"]\n                n += 1\n'),
    'two blanks per step instead of four': (
        'app/orders.py', LOOP.replace('    ', '  '), LOOP.replace('    ', '  ') + '\n    n += 1',
        '                s += i["price"] * i["qty"]\n', '                s += i["price"] * i["qty"]\n                n += 1\n'),
    'blanks instead of tabs': (
        'web/cart.js', '    for (const i of items) {\n        s += i.price * i.qty;\n    }',
        '    for (const i of items) {\n        if (i.qty > 0) {\n            s += i.price * i.qty;\n        }\n    }',
        '\t\ts += i.price * i.qty;\n', '\t\tif (i.qty > 0) {\n\t\t\ts += i.price * i.qty;\n\t\t}\n'),
    'blanks instead of tabs in a Makefile': (
        'Makefile', 'build:\n    echo build\n    touch out', 'build:\n    echo build\n    echo more\n    touch out',
        '\techo build\n', '\techo build\n\techo more\n'),
    'quoted with blanks, new lines with the tabs of the file': (
        'web/cart.js', 'export function total(items) {\n    let s = 0;',
        'export function total(items) {\n\tif (!items) {\n\t\treturn 0;\n\t}\n    let s = 0;',
        '\tlet s = 0;\n', '\tif (!items) {\n\t\treturn 0;\n\t}\n\tlet s = 0;\n'),
    'YAML one level too far left': (
        'deploy.yaml', 'db:\n  image: b\n  ports:\n    - 5432', 'db:\n  image: b\n  ports:\n    - 5432\n  restart: always',
        '      - 5432\n', '      - 5432\n    restart: always\n'),
    'line numbers of read_file': (
        'app/orders.py', '    9|     def total(self):\n   10|         s = 0', '    9|     def total(self):\n   10|         s = 1',
        's = 0', 's = 1'),
    'line numbers with a tab, as cat -n shows them': (
        'app/orders.py', '10\t        s = 0', '10\t        s = 1', 's = 0', 's = 1'),
    'line numbers only in the old text': (
        'app/orders.py', '   10|         s = 0', '        s = 1', 's = 0', 's = 1'),
    'straight instead of typographic quotes, dash and ellipsis': (
        'notes.md', 'Die "Größe" - siehe Anhang...\nZweite Zeile "x"', 'Die "Größe" - siehe Anhang...\nDritte Zeile',
        'Zweite Zeile “x”', 'Dritte Zeile'),
    'CRLF file quoted with LF': (
        'src/Main.java', '        print("Grüße");\n    }', '        print("Hallo");\n        return;\n    }',
        'print("Grüße");\r\n', 'print("Hallo");\r\n        return;\r\n'),
    'a file with mixed line ends': ('mixed.txt', 'one\ntwo', 'one\nTWO', 'two', 'TWO'),
    'a file with form feed and U+2028': ('form.py', 'b = 2', 'b = 5', 'b = 2', 'b = 5'),
    'a file with a byte order mark, first line': ('bom.py', 'x = 1', 'x = 5', 'x = 1', 'x = 5'),
    'a file in Windows-1252': ('legacy.php', 'echo $title;', 'echo "ä" . $title;', b'echo $title;', b'echo "\xe4" . $title;'),
    'a file in UTF-16': ('wide.txt', 'zwei ü', 'zwei ö', 'ü'.encode('utf-16-le'), 'ö'.encode('utf-16-le')),
    'a file without a line end at the end': ('noeol.txt', 'b', 'c', b'\nb', b'\nc'),
}


@pytest.mark.parametrize('case', QUOTES)
def test_an_imprecise_but_clear_quote_changes_exactly_the_intended_bytes(box, case):
    rel, old, new, *place = QUOTES[case]
    answer, changed = box.changes('edit_file', path=rel, old_string=old, new_string=new)
    assert changed == swapped(rel, *place)
    assert answer.startswith(f'{rel} changed')
    if 'line numbers' in case:
        assert 'line number prefixes removed' in answer


@pytest.mark.parametrize('case', QUOTES)
def test_multi_edit_follows_the_same_rules(box, case):
    rel, old, new, *place = QUOTES[case]
    assert box.changes('multi_edit', path=rel, edits=[{'old_string': old, 'new_string': new}])[1] == swapped(rel, *place)


def _as_written(kind, lines, unit):
    """``lines`` of the file as a model may write them down."""
    step = {'two blanks': '  ', 'tabs or blanks': '    ' if unit == '\t' else '\t'}.get(kind)
    if step:
        return [re.sub(f'^({unit})+', lambda m: step * (len(m.group()) // len(unit)), line) for line in lines]
    if kind == 'too deep':
        return [unit + line if line.strip() else line for line in lines]
    if kind == 'blanks at the end':
        return [line + ' ' * (n % 3) for n, line in enumerate(lines)]
    cut = min(len(line) - len(line.lstrip()) for line in lines if line.strip())
    return [line[cut:] for line in lines]


@pytest.mark.parametrize('kind', ['too far left', 'too deep', 'two blanks', 'tabs or blanks', 'blanks at the end'])
@pytest.mark.parametrize('rel', ['app/orders.py', 'web/cart.js'])
def test_every_place_of_a_file_is_edited_right_or_not_at_all(rel, kind):
    content = FILES[rel].decode()
    lines, unit = content.split('\n')[:-1], '\t' if rel == 'web/cart.js' else '    '
    done = refused = 0
    for size in (1, 2, 3, 5):
        for start in range(len(lines) - size + 1):
            old = lines[start:start + size]
            at = next((n for n in reversed(range(size)) if old[n].strip()), None)
            if at is None:
                continue
            lead = old[at][:len(old[at]) - len(old[at].lstrip())]
            for new in ([*old[:at], old[at] + ' // new', *old[at + 1:]],
                        [*old[:at + 1], lead + 'if new:', lead + unit + 'pass', *old[at + 1:]], [*old[:at], *old[at + 1:]],
                        [*old[:at], lead + 'if new:', unit + old[at], *old[at + 1:]], [*old[:at], unit + old[at], *old[at + 1:]]):
                written = _as_written(kind, [*old, *new], unit)
                quote, text = '\n'.join(written[:size]), '\n'.join(written[size:])
                if quote in content or not new:  # exact text is replaced as it is written
                    continue
                try:
                    got, _ = apply_edit(content, quote, text, False, 'x.txt')
                except ToolError:
                    refused += 1
                    continue
                want = [*lines[:start], *new, *lines[start + size:]]
                assert [line.rstrip() for line in got.split('\n')[:-1]] == want, (quote, text)
                done += 1
    assert done > 4 * refused


def test_a_quote_from_the_first_letter_on_moves_the_lines_below(box):
    box.run('edit_file', path='app/orders.py', old_string='s = 0', new_string='s = 0\nif not self.items:\n    return s')
    assert b'        s = 0\n        if not self.items:\n            return s\n' in box.bytes('app/orders.py')
    box.run('edit_file', path='app/orders.py', old_string='return Order(json.load(fh))',  # a function behind it is meant as written
            new_string='return Order(json.load(fh))\n\n\ndef empty():\n    return Order([])')
    assert box.bytes('app/orders.py').endswith(b'        return Order(json.load(fh))\n\n\ndef empty():\n    return Order([])\n')


def test_the_syntax_decides_between_two_readings_of_a_yaml_edit(box):
    pytest.importorskip('yaml')  # an optional package; without it kcode does not guess
    for text in ('image: b\nrestart: always', 'image: b\n    restart: always'):  # the one valid reading of each
        changed = box.changes('edit_file', path='deploy.yaml', old_string='image: b', new_string=text)[1]
        assert changed == swapped('deploy.yaml', '    image: b\n', '    image: b\n    restart: always\n')
        box.put('deploy.yaml', FILES['deploy.yaml'])


@pytest.mark.parametrize('rel, content, old, line, every', [
    ('a.py', 'def main():\n    a()\n    b()\n', 'b()', 'c()', False), ('a.py', 'if a:\n    x = 1\nif b:\n    x = 1\n', 'x = 1', 'z()', True),
    ('a.yaml', 'web:\n  image: a\n', 'image: a', 'restart: always', False)], ids=['end of a function', 'every place', 'YAML'])
def test_new_lines_whose_level_is_open_are_refused_and_the_shown_text_works(box, rel, content, old, line, every):
    box.put(rel, content.encode())
    text = box.refused('edit_file', path=rel, old_string=old, new_string=f'{old}\n{line}', replace_all=every)
    quote = text.split('the same way:\n', 1)[1]
    lead = quote[:-len(old)]
    assert quote == lead + old and lead.isspace()
    assert box.changes('edit_file', path=rel, old_string=quote, new_string=f'{quote}\n{lead}{line}', replace_all=every)[1] \
        == {rel: content.replace(quote, f'{quote}\n{lead}{line}').encode()}


def test_a_line_quoted_with_a_part_of_its_indentation(box):
    changed = box.changes('edit_file', path='web/cart.js', old_string='s += i.price', new_string='s += 1 * i.price')[1]
    assert changed == swapped('web/cart.js', 's += i.price', 's += 1 * i.price')
    box.put('a.js', b'function f() {\n    let y = 2;\n    return y;\n}\n')
    changed = box.changes('edit_file', path='a.js', old_string='  return y;', new_string='  if (y) {\n    log(y);\n  }\n  return y;')[1]
    assert changed == {'a.js': b'function f() {\n    let y = 2;\n    if (y) {\n        log(y);\n    }\n    return y;\n}\n'}


def test_a_deleted_line_does_not_leave_its_indentation_to_the_next(box):
    text = b'class A:\n    def f(self):\n        self.x = 1\n    def g(self):\n        return 2\n'
    box.put('a.py', text)
    changed = box.changes('edit_file', path='a.py', old_string='self.x = 1\n    def g(self):', new_string='def g(self):')[1]
    assert changed == {'a.py': text.replace(b'        self.x = 1\n', b'')}
    box.put('a.py', text.replace(b'    def g', b'\n    def g'))
    changed = box.changes('edit_file', path='a.py', old_string='self.x = 1\n\n    def g', new_string='\n    def g')[1]
    assert changed == {'a.py': text.replace(b'        self.x = 1\n', b'\n')}


DELETED = [
    ('a.js', 'async function f() {\n  await one();\n  await two();\n}\n', 'await ', True),
    ('a.ts', 'namespace n {\n  export const a = 1;\n  export const b = 2;\n}\n', 'export ', True),
    ('a.py', 'def f(y):\n    not_y = 2\n    return y\n', 'not_', False),
    ('a.yaml', 'server:\n  debug: true\n  port: 80\n', 'debug: true\n  ', False),
    ('b.py', 'class A:\n    def f(self):\n        # x = 1\n        return 2\n', '# ', False)]


@pytest.mark.parametrize('name, text, old, everywhere', DELETED, ids=['js', 'ts', 'name', 'yaml', 'comment'])
def test_deleting_the_start_of_a_line_keeps_its_indentation(box, name, text, old, everywhere):
    expected = {name: text.replace(old, '').encode()}
    box.put(name, text.encode())
    assert box.changes('edit_file', path=name, old_string=old, new_string='', replace_all=everywhere)[1] == expected
    box.put(name, text.encode())
    edits = [{'old_string': old, 'new_string': '', 'replace_all': everywhere}]
    assert box.changes('multi_edit', path=name, edits=edits)[1] == expected


@pytest.mark.parametrize('new, result', [
    ('    port: 8080', '    port: 8080'), ('    port: 8080\n    tls: true', '    port: 8080\n    tls: true'),
    ('port: 8080', '    port: 8080')])
def test_an_indentation_only_in_the_new_text_is_not_doubled(box, new, result):
    text = 'server:\n  web:\n    host: x\n    port: 80\n'
    box.put('a.yaml', text.encode())
    shown, changed = box.changes('edit_file', path='a.yaml', old_string='port: 80', new_string=new)
    assert changed == {'a.yaml': text.replace('    port: 80', result).encode()}
    assert (INDENT_NOTE in shown) is new.startswith(' ')


def test_new_lines_inside_brackets_get_the_indentation_of_the_quoted_one(box):
    box.put('a.py', b'def f():\n    return {\n        "a": 1,\n    }\n')
    changed = box.changes('edit_file', path='a.py', old_string='"a": 1,', new_string='"a": 1,\n"b": 2,')[1]
    assert changed == {'a.py': b'def f():\n    return {\n        "a": 1,\n        "b": 2,\n    }\n'}


BODY = 'def f(y):\n    for i in y:\n        a(i)\n    b()\n    return 1\n'


@pytest.mark.parametrize('old, new, result', [
    ('for i in y:\n    a(i)\nb()', 'for i in y:\n    a(i)\n    b(i)', BODY.replace('    b()', '        b(i)')),
    ('for i in y:\n    a(i)\nb()', 'for i in y:\n    a(i)\n    b()', BODY.replace('    b()', '        b()')),
    ('a(i)\nb()', 'if i:\n    a(i)\nb()', BODY.replace('        a(i)', '        if i:\n            a(i)')),
    ('for i in y:\n  a(i)\nb()', '    for i in z:\n        a(i)\n    b()', BODY.replace('in y', 'in z'))],
    ids=['into the loop, changed', 'into the loop', 'under a condition', 'the new lines as in the file'])
def test_a_changed_indentation_is_a_change(box, old, new, result):
    box.put('a.py', BODY.encode())
    try:
        assert box.changes('edit_file', path='a.py', old_string=old, new_string=new)[1] == {'a.py': result.encode()}
    except ToolError as err:  # a(i) and b() stand on different levels, the quote says one: only the shown text can help
        assert 'if i' in new and str(err).endswith('        a(i)\n    b()')


def test_a_hunk_at_its_line_number_beats_the_same_text_elsewhere(box):
    box.put('a.txt', b'end\n' + b'x\n' * 20 + b'    end\n')
    assert box.changes('apply_patch', patch='--- a/a.txt\n+++ b/a.txt\n@@ -22,1 +22,2 @@\n end\n+more\n')[1] \
        == {'a.txt': b'end\n' + b'x\n' * 20 + b'    end\n    more\n'}


def test_a_character_the_encoding_lacks_is_refused_and_the_offered_way_works(box):
    text = box.refused('edit_file', path='legacy.php', old_string='echo $title;', new_string='echo "→";')
    assert 'cp1252' in text and '→' in text
    command = re.search(r"shell\(command='(.+)'\)", text).group(1)  # the offered conversion as it stands
    assert box.run('shell', command=command).startswith('exit 0')
    assert box.changes('edit_file', path='legacy.php', old_string='echo $title;', new_string='echo "→";')[1] \
        == {'legacy.php': '<?php\n// Größe\n$title = "Übersicht";\necho "→";\n'.encode()}


# ---- edit_file: an unclear quote is refused ------------------------------------------------------------------
def test_a_place_the_quote_does_not_show_is_refused_and_the_shown_text_works(box):
    text = box.refused('edit_file', path='deploy.yaml', old_string='  image: b\n  ports:\n  - 5432',
                       new_string='  image: c\n  ports:\n  - 5433\n  restart: always')
    quote = text.split('the same way:\n', 1)[1]
    assert quote == '    image: b\n    ports:\n      - 5432'
    changed = box.changes('edit_file', path='deploy.yaml', old_string=quote, new_string=quote.replace('5432', '5433'))[1]
    assert changed == swapped('deploy.yaml', '5432', '5433')


def test_a_match_inside_a_longer_number_or_word_is_refused(box):
    box.put('a.py', b'RATE = 10\nLIMIT = 100\n')
    text = box.refused('edit_file', path='a.py', old_string='LIMIT = 10', new_string='LIMIT = 20')
    assert 'LIMIT = 100' in text
    box.put('a.py', b'read_timeout = 30\n')  # the number is whole, only the word before it is not
    answer, changed = box.changes('edit_file', path='a.py', old_string='timeout = 30', new_string='timeout = 60')
    assert changed == {'a.py': b'read_timeout = 60\n'} and 'read_timeout = 30' in answer


def test_numbers_of_a_table_are_not_taken_for_line_numbers(box):
    box.put('d.tsv', b'11\tapple\n13\tfoo\n')
    assert '13\tfoo' in box.refused('edit_file', path='d.tsv', old_string='12\tfoo', new_string='12\tbar')


def test_several_places_are_refused_and_named(box):
    text = box.refused('edit_file', path='app/dup.py', old_string='    return None', new_string='    return x')
    assert re.search(r'\b3\b.*\b8\b', text) and 'replace_all' in text
    changed = box.changes('edit_file', path='app/dup.py', old_string='    return None', new_string='    return x', replace_all=True)[1]
    assert changed == {'app/dup.py': FILES['app/dup.py'].replace(b'return None', b'return x')}


def test_text_that_is_not_there_names_the_closest_lines_and_an_edit_made_before(box):
    text = box.refused('edit_file', path='app/orders.py', old_string='return self.total() * 0.16',
                       new_string='return self.total() * 0.19')
    assert 'already stands in line 19' in text and 'Closest match from line 19' in text
    quote = re.search(r'^ *19\| (.+)$', text, re.M).group(1)
    assert box.changes('edit_file', path='app/orders.py', old_string=quote, new_string=quote.replace('0.19', '0.07'))[1] \
        == swapped('app/orders.py', '0.19', '0.07')


def test_an_empty_old_string_creates_a_missing_file_only(box):
    assert box.changes('edit_file', path='app/new.py', old_string='', new_string='x = 1\n')[1] == {'app/new.py': b'x = 1\n'}
    assert 'write_file' in box.refused('edit_file', path='app/orders.py', old_string='', new_string='x = 1\n')


def test_a_binary_file_is_never_edited(box):
    for name, args in (('edit_file', dict(old_string='PNG', new_string='JPG')), ('read_file', {}),
                       ('multi_edit', dict(edits=[dict(old_string='PNG', new_string='JPG')]))):
        assert 'binary file' in box.refused(name, path='logo.png', **args)


def test_large_files_are_edited_and_refused_quickly(box):
    for name, lines in (('large.txt', 15000), ('huge.txt', 200000)):
        box.put(name, ''.join(f'value_{i} = {i}\n' for i in range(lines)).encode())
        start = time.monotonic()
        box.run('edit_file', path=name, old_string=f'  value_{lines - 1} = {lines - 1}', new_string=f'  value_{lines - 1} = x')
        text = box.refused('edit_file', path=name, old_string='valeu_7000 = 7000', new_string='')
        assert 'value_7000 = 7000' in text or 'use search(pattern=...)' in text
        assert time.monotonic() - start < 20
        assert box.bytes(name).endswith(f'value_{lines - 2} = {lines - 2}\nvalue_{lines - 1} = x\n'.encode())


# ---- multi_edit and write_file: other shapes of the same intention --------------------------------------------
PAIR = {'old_string': 's = 0', 'new_string': 's = 1'}


@pytest.mark.parametrize('edits', [
    PAIR, [PAIR], json.dumps([PAIR]), [json.dumps(PAIR)], [{'old_str': 's = 0', 'new_str': 's = 1'}],
    [{'old_text': 's = 0', 'new_text': 's = 1'}], [{'oldString': 's = 0', 'newString': 's = 1', 'replaceAll': False}],
    [{**PAIR, 'path': 'app/orders.py'}]], ids=lambda e: json.dumps(e)[:40])
def test_multi_edit_reads_other_shapes_of_the_same_edits(box, edits):
    assert box.changes('multi_edit', path='app/orders.py', edits=edits)[1] == swapped('app/orders.py', 's = 0', 's = 1')


def test_multi_edit_refuses_what_it_cannot_read_or_what_is_for_another_file(box):
    assert 'web/cart.js' in box.refused('multi_edit', path='app/orders.py', edits=[{**PAIR, 'path': 'web/cart.js'}])
    text = box.refused('multi_edit', path='app/orders.py', edits=[PAIR, {'search': 'a', 'replace': 'b'}])
    assert 'entry 2' in text and all(key in text for key in ('old_string', 'new_string'))


@pytest.mark.parametrize('content, written', [
    ({'a': 1}, b'{\n  "a": 1\n}'), ('```python\nx = 1\n```\n', b'x = 1\n'), ('    1| x = 1\n    2| y = 2\n', b'x = 1\ny = 2\n')],
    ids=['a JSON value', 'code fence', 'line numbers'])
def test_write_file_says_what_it_took_off_the_content(box, content, written):
    answer, changed = box.changes('write_file', path='new.json' if isinstance(content, dict) else 'new.py', content=content)
    assert [data.rstrip(b'\n') for data in changed.values()] == [written.rstrip(b'\n')]
    assert 'Note:' in answer or '[Read:' in answer


def test_a_list_is_written_as_json_only_into_a_json_file(box):
    assert box.changes('write_file', path='new.json', content=['a'])[1] == {'new.json': b'[\n  "a"\n]\n'}
    assert 'import os' in box.refused('write_file', path='new.py', content=['import os', 'print(os)'])


def test_write_file_keeps_encoding_and_byte_order_mark(box):
    assert box.changes('write_file', path='legacy.php', content='<?php\n// Größe\n')[1] == {'legacy.php': '<?php\n// Größe\n'.encode('latin-1')}
    assert box.changes('write_file', path='bom.py', content='x = 2\n')[1] == {'bom.py': b'\xef\xbb\xbfx = 2\n'}


def test_a_markdown_file_keeps_its_own_code_fences(box):
    text = '```sh\nmake\n```\n\nThen run it.\n\n```sh\nmake test\n```\n'
    assert box.changes('write_file', path='HOWTO.md', content=text)[1] == {'HOWTO.md': text.encode()}


# ---- apply_patch ------------------------------------------------------------------------------------------------
TAX = '     def tax(self):\n-        return self.total() * 0.19\n+        return self.total() * 0.07\n'
HEAD = '--- a/app/orders.py\n+++ b/app/orders.py\n'
PATCHES = {
    'right numbers': HEAD + '@@ -18,2 +18,2 @@\n' + TAX,
    'wrong numbers': HEAD + '@@ -3,9 +3,9 @@\n' + TAX,
    'dots instead of numbers': HEAD + '@@ ... @@\n' + TAX,
    'no numbers': HEAD + '@@\n' + TAX,
    'a name instead of numbers': HEAD + '@@ def tax @@\n' + TAX,
    'no hunk header': HEAD + TAX,
    'git header': 'diff --git a/app/orders.py b/app/orders.py\nindex 1..2 100644\n' + HEAD + '@@ -18,2 +18,2 @@\n' + TAX,
    'code fence': '```diff\n' + HEAD + '@@ -18,2 +18,2 @@\n' + TAX + '```\n',
    'Begin Patch': '*** Begin Patch\n*** Update File: app/orders.py\n@@ def tax(self):\n' + TAX.split('\n', 1)[1] + '*** End Patch',
}


@pytest.mark.parametrize('case', PATCHES)
def test_every_common_patch_format_changes_exactly_the_place(box, case):
    assert box.changes('apply_patch', patch=PATCHES[case])[1] == swapped('app/orders.py', '0.19', '0.07')


@pytest.mark.parametrize('rel, hunk, old, new', [
    ('form.py', '@@ -1,1 +1,1 @@\n-a = 1\n+a = 9\n', 'a = 1', 'a = 9'),
    ('mixed.txt', '@@ -4,1 +4,1 @@\n-four\n+FOUR\n', 'four', 'FOUR'),
    ('noeol.txt', '@@ -1,2 +1,2 @@\n-a\n+A\n b\n', 'a\n', 'A\n'),
    ('src/Main.java', '@@ -3,1 +3,1 @@\n-        print("Grüße");\n+        print("Hallo");\n', 'Grüße', 'Hallo'),
    ('query.sql', '@@ -1,2 +1,2 @@\n--- old comment\n+-- new comment\n SELECT 1;\n', '-- old', '-- new'),
    ('legacy.php', '@@ -4,1 +4,1 @@\n-echo $title;\n+echo 1;\n', b'echo $title;', b'echo 1;'),
    ('Makefile', '@@ -3,3 +3,4 @@\n build:\n     echo build\n+    echo more\n     touch out\n', '\techo build\n', '\techo build\n\techo more\n'),
])
def test_a_patch_keeps_every_other_byte_of_the_file(box, rel, hunk, old, new):
    assert box.changes('apply_patch', patch=f'--- a/{rel}\n+++ b/{rel}\n{hunk}')[1] == swapped(rel, old, new)


def test_a_patch_creates_and_deletes_files(box):
    new = '--- /dev/null\n+++ b/app/new.py\n@@ -0,0 +1,2 @@\n+x = 1\n+y = 2\n'
    gone = '--- a/web/a.ts\n+++ /dev/null\n@@ -1,1 +0,0 @@\n-export const a = 1;\n'
    assert box.changes('apply_patch', patch=new + gone)[1] == {'app/new.py': b'x = 1\ny = 2\n', 'web/a.ts': None}


def test_an_ambiguous_hunk_is_refused_and_the_named_header_works(box):
    hunk = '     x = 1\n-    return None\n+    return x\n'
    head = '--- a/app/dup.py\n+++ b/app/dup.py\n'
    text = box.refused('apply_patch', patch=head + '@@ -40,2 +40,2 @@\n' + hunk)
    assert '2 places (lines 2, 7)' in text
    header = re.search(r'\(@@ (-\d+,\d+) … @@', text).group(1)
    changed = box.changes('apply_patch', patch=head + f'@@ {header} {header.replace("-", "+")} @@\n' + hunk)[1]
    assert changed == {'app/dup.py': FILES['app/dup.py'].replace(b'return None', b'return x', 1)}


def test_added_lines_without_a_place_are_refused_and_the_shown_hunk_works(box):
    head = '--- a/app/orders.py\n+++ b/app/orders.py\n@@ -10,1 +10,2 @@\n'
    text = box.refused('apply_patch', patch=head + '+        n = 0\n')
    shown = text.split('e.g.\n', 1)[1]
    assert box.changes('apply_patch', patch=head + shown + '\n')[1]['app/orders.py'].count(b'        n = 0\n') == 1


def test_new_file_lines_without_a_plus_are_refused_and_the_offered_call_works(box):
    text = box.refused('apply_patch', patch='--- /dev/null\n+++ b/new.py\n@@ -0,0 +1,2 @@\nx = 1\ny = 2\n')
    assert '"+" before every line' in text and 'write_file' in text
    assert box.changes('apply_patch', patch='--- /dev/null\n+++ b/new.py\n@@ -0,0 +1,2 @@\n+x = 1\n+y = 2\n')[1] == {'new.py': b'x = 1\ny = 2\n'}


def test_one_failing_file_leaves_all_files_alone(box):
    text = box.refused('apply_patch', patch=PATCHES['right numbers'] + '--- a/web/a.ts\n+++ b/web/a.ts\n@@ -1,1 +1,1 @@\n-nothing like it\n+x\n')
    assert 'web/a.ts' in text and 'nothing written' in text


CS, LONG = b'\xef\xbb\xbfusing A;\nclass B {}\n', b''.join(b'line %d\n' % n for n in range(20))


@pytest.mark.parametrize('before, after', [
    ({'a.py': FILES['app/orders.py'], 'b.js': FILES['web/cart.js']},
     {'a.py': FILES['app/orders.py'].replace(b'0.19', b'0.07'), 'b.js': FILES['web/cart.js'].replace(b's = 0', b's = 1')}),
    ({'a.md': b'# T\n\nLine one\nLine two\n'}, {'a.md': b'# T\n\nLine one  \nLine two\n'}),
    ({'a.py': b'a = 1  \nb = 2\n    \nc = 3\n'}, {'a.py': b'a = 1\nb = 3\n\nc = 3\n'}),
    ({'a.py': BODY.encode()}, {'a.py': BODY.replace('    b()', '        b()').encode()}),
    ({'a.cs': CS}, {'a.cs': CS.replace(b'using A', b'using B')}), ({'a.cs': CS}, {}),
    ({'a.txt': LONG}, {'b.txt': LONG.replace(b'line 3\n', b'three\n')}), ({}, {'a.py': b'a = 1\n\nb = 2\n\n'}),
    ({'a.txt': b'a\nb'}, {'a.txt': b'a\nb\n'}), ({'a.txt': b'a\nb\n'}, {'a.txt': b'a\nc'})],
    ids=['two files', 'blanks at the end added', 'blanks at the end removed', 'indented', 'byte order mark', 'byte order mark, deleted',
         'renamed and changed', 'new with blank lines', 'line end at the end added', 'line end at the end removed'])
def test_a_diff_of_git_applies_as_it_is(box, before, after):
    for rel, data in before.items():
        box.put(rel, data)
    git(box.repo, 'add', '-A')
    git(box.repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'before', '--allow-empty')
    for rel in before:
        (box.repo / rel).unlink()
    for rel, data in after.items():
        box.put(rel, data)
    git(box.repo, 'add', '-A')
    diff = subprocess.run(['git', 'diff', '--cached', '-M'], cwd=box.repo, capture_output=True, check=True).stdout.decode()
    git(box.repo, 'reset', '-q', '--hard')
    assert box.changes('apply_patch', patch=diff)[1] == {**{rel: None for rel in before if rel not in after}, **after}


def test_a_blank_line_of_a_new_file_needs_no_plus(box):
    patch = '*** Begin Patch\n*** Add File: new.py\n+a = 1\n\n+b = 2\n*** End Patch\n'
    assert box.changes('apply_patch', patch=patch)[1] == {'new.py': b'a = 1\n\nb = 2\n'}


def test_hunks_in_another_order_hit_their_line_numbers(box):
    box.put('a.py', ''.join(f'def f{n}():\n    x = 1\n    return {n}\n\n' for n in range(6)).encode())
    first, last = ('@@ -2,1 +2,1 @@\n-    x = 1\n+    x = 2\n', '@@ -22,1 +22,4 @@\n-    x = 1\n+    x = 3\n+    y = 1\n+    z = 1\n+    w = 1\n')
    changed = box.changes('apply_patch', patch='--- a/a.py\n+++ b/a.py\n' + last + first)[1]['a.py'].decode()
    assert changed.startswith('def f0():\n    x = 2\n') and 'def f5():\n    x = 3\n    y = 1\n' in changed and changed.count('x = 1') == 4


# ---- paths ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize('path', ['./app/orders.py', '{repo}/app/orders.py', 'shop/app/orders.py', '/app/orders.py', 'app\\orders.py',
                                  '`app/orders.py`', '"app/orders.py"', 'file://{repo}/app/orders.py', 'a/app/orders.py', 'app/orders.py:9'])
def test_reading_understands_every_notation_of_a_path(box, path):
    assert '    1| """Orders."""' in box.run('read_file', path=path.format(repo=box.repo), limit=1)


@pytest.mark.parametrize('name, args', [('read_file', {}), ('edit_file', PAIR), ('multi_edit', {'edits': [PAIR]}), ('outline', {})])
@pytest.mark.parametrize('path', ['orders.py', 'app/order.py', 'APP/orders.py', 'src/app/orders.py'])
def test_a_path_that_does_not_exist_names_the_file_and_that_call_works(box, name, args, path):
    try:
        answer = box.run(name, path=path, **args)
    except (ToolError, ValueError) as err:
        path = re.search(r"path='([^']+)'", str(err)).group(1)
        answer = box.run(name, path=path, **args)
    assert 'app/orders.py' in answer


def test_an_edit_never_moves_to_another_file_by_itself(box):
    for path in ('shop/app/orders.py', 'orders.py', '/app/orders.py'):
        assert box.refused('edit_file', path=path, **PAIR)


@pytest.mark.parametrize('args', [dict(start_line=9, end_line=11), dict(view_range=[9, 11]), dict(lines='9-11'), dict(start=9, end=11),
                                  dict(offset='9', limit='3'), dict(offset=9.0, limit=3)])
def test_line_ranges_in_other_words(box, args):
    assert re.findall(r'^ +(\d+)\|', box.run('read_file', path='app/orders.py', **args), re.M) == ['9', '10', '11']


def test_reading_names_the_real_line_numbers_of_the_file(box):
    assert '    4| c = ' in box.run('read_file', path='form.py')  # only \n ends a line, as for every other tool
    assert '// Größe' in box.run('read_file', path='legacy.php') and 'zwei ü' in box.run('read_file', path='wide.txt')


# ---- glob and search ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize('pattern, files', [
    ('./app/ord*.py', ['app/orders.py']), ('{repo}/app/ord*.py', ['app/orders.py']), ('shop/app/ord*.py', ['app/orders.py']),
    ('*.{ts,tsx}', ['web/a.ts', 'web/b.tsx']), ('web/*.ts, web/*.tsx', ['web/a.ts', 'web/b.tsx']), ('src', ['src/Main.java']),
    ('src/', ['src/Main.java']), ('web/*.ts web/*.tsx', ['web/a.ts', 'web/b.tsx']), ('WEB/*.ts', ['web/a.ts']), ('app/orders.py', ['app/orders.py'])])
def test_glob_understands_the_usual_notations(box, pattern, files):
    assert [line for line in box.run('glob', pattern=pattern.replace('{repo}', str(box.repo))).split('\n')[1:] if line] == files


def test_glob_finds_names_with_blanks(box):
    box.put('docs/My Report 1.md', b'x\n')
    assert box.run('glob', pattern='docs/My Report*.md').split('\n')[1:] == ['docs/My Report 1.md']
    assert box.run('glob', pattern='Q1 *.md').startswith('No files')


def test_glob_without_a_match_names_similar_files(box):
    assert 'app/orders.py' in box.run('glob', pattern='orders')


@pytest.mark.parametrize('pattern, hit', [
    ('def total(', 'app/orders.py:9:'), ('total\\|nothing', 'app/orders.py:9:'), ('$title', 'legacy.php:4:'),
    ('(?<=def )tax', 'app/orders.py:18:'), ('Übersicht', 'notes.md:1:'), ('Grüße', 'src/Main.java:3:'), ('self.items = items\n', 'app/orders.py:7:')])
def test_search_finds_what_was_meant_and_says_how_it_read_it(box, pattern, hit):
    assert hit in box.run('search', pattern=pattern)


@pytest.mark.skipif(not shutil.which('rg'), reason='compares with ripgrep')
@pytest.mark.parametrize('options', [{'pattern': 'self.items = items\n'}, {'pattern': r'items\n\n'}, {'pattern': r'^\n^\s+def'}, {'pattern': r':\n\s+return'},
                                     {'pattern': 'items\n\n', 'fixed': True}, {'pattern': r'ITEMS$\n', 'ignore_case': True}, {'pattern': r'nothing\nlike this'}])
def test_search_over_line_ends_finds_the_same_without_ripgrep(box, monkeypatch, options):
    with_ripgrep = box.run('search', **options)
    monkeypatch.setattr(shutil, 'which', lambda name, *more: None)
    assert box.run('search', **options) == with_ripgrep and with_ripgrep.startswith('No hits' if 'nothing' in options['pattern'] else 'Hits')


def test_search_without_hits_does_not_claim_more_than_it_searched(box):
    assert '.gitignore' in box.run('search', pattern='nowhere to be found')


def test_search_symbol_with_class_or_call(box):
    for symbol in ('Order.total', 'Order::total', 'total()'):
        assert 'definition app/orders.py:9' in box.run('search', symbol=symbol)


# ---- arguments in other shapes ---------------------------------------------------------------------------------------
@pytest.mark.parametrize('name, raw', [
    ('read_file', json.dumps(json.dumps({'path': 'app/orders.py', 'limit': 1}))),
    ('read_file', '{"arguments": {"path": "app/orders.py", "limit": 1}}'),
    ('read_file', '{"name": "read_file", "arguments": {"path": "app/orders.py", "limit": 1}}'),
    ('Read_File', '{"path": "app/orders.py", "limit": 1}'), ('functions.read_file', '{"path": "app/orders.py", "limit": 1}'),
    ('read-file', '{"file_path": "app/orders.py", "limit": 1}'), ('read_file', '{"path": ["app/orders.py"], "limit": "1"}'),
    ('read_file', '{"path": "app/orders.py", "limit": 1, "offset": null, "description": "look at the orders"}')])
def test_the_same_call_in_other_shapes(box, name, raw):
    assert '    1| """Orders."""' in box.raw(name, raw)


@pytest.mark.parametrize('name, args', [
    ('git_log', {'n': 1}), ('git_show', {'commit': 'HEAD'}), ('git_status', {'path': '.'}), ('search', {'query': 'tax', 'include': '*.py'}),
    ('glob', {'dir': 'app', 'pattern': '*.py'}), ('diagnostics', {'files': 'app/orders.py', 'checkers': 'x'}),
    ('shell', {'cmd': 'echo hi'}), ('shell', {'command': ['bash', '-lc', 'echo hi']}), ('shell', {'command': '```bash\necho hi\n```'})])
def test_other_names_and_shapes_are_read_or_refused_with_the_valid_values(box, name, args):
    try:
        assert box.run(name, **args)
    except ToolError as err:
        assert name == 'diagnostics' and 'allowed for these files' in str(err)
        assert 'Diagnostics for 1 file' in box.run(name, files=args['files'])


def test_every_parameter_hint_names_a_call_that_works(box):
    box.run('edit_file', path='app/orders.py', **PAIR)
    git(box.repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qam', 'two')
    followed = {
        'edit_file': ({'path': 'app/orders.py', 'edits': [{'old_string': 's = 1', 'new_string': 's = 2'}]},
                      'multi_edit', {'path': 'app/orders.py', 'edits': [{'old_string': 's = 1', 'new_string': 's = 2'}]}, 'changed'),
        'git_diff': ({'rev': 'HEAD~1'}, 'shell', None, '-        s = 0')}
    assert {tool for tool, _ in PARAM_HINTS} == set(followed)
    for tool, (wrong, right, args, expected) in followed.items():
        text = box.refused(tool, **wrong)
        assert right + '(' in text
        if args is None:
            command = re.search(r"command=(['\"])(.+?)\1", text).group(2)
            args = {'command': re.sub(r'<[^>]*>|REV', 'HEAD~1', command)}
        assert expected in box.run(right, **args)


# ---- git, stored outputs, notes, finish --------------------------------------------------------------------------------
def test_a_wrong_path_is_no_empty_diff_or_log(box):
    box.run('edit_file', path='app/orders.py', **PAIR)
    for name, shown in (('git_diff', '+        s = 1'), ('git_log', 'start'), ('git_show', '+class Order:')):
        path = re.search(r"path='([^']+)'", box.refused(name, path='orders.py')).group(1)
        assert shown in box.run(name, path=path) and shown in box.run(name, path='./app/orders.py')
    assert box.run('git_diff', path='web/a.ts') == '(no diff)'
    (box.repo / 'web/a.ts').unlink()  # deleted, but known to git
    assert '-export const a = 1;' in box.run('git_diff', path='web/a.ts') and 'start' in box.run('git_log', path='web/a.ts')


def test_git_shows_files_in_their_own_encoding(box):
    box.run('edit_file', path='legacy.php', old_string='echo $title;', new_string='echo 1;')
    box.put('new.txt', 'Größe\n'.encode('latin-1'))
    box.put('new.bin', b'\0\1\2')
    diff = box.run('git_diff')
    assert ' // Größe' in diff and '+Größe' in diff and '(new binary file new.bin)' in diff and '\ufffd' not in diff
    assert '// Größe' in box.run('git_show', path='legacy.php', file_content=True) and 'Größe' in box.run('git_blame', path='legacy.php')
    assert box.run('git_diff', cached=True).startswith('(no diff)')  # nothing is staged


def test_a_stored_output_in_other_words(box):
    ident = box.ctx.store.put('first (a\nsecond\nthird\n', 'shell(make)')
    for args in ({'id': ident}, {'id': '1'}, {'id': 't1'}, {'output_id': ident}, {'id': ident, 'start_line': 1, 'end_line': 1}):
        assert '\nfirst (a' in box.run('read_output', **args)
    assert '1:first (a' in box.run('read_output', id=ident, pattern='first (')
    text = box.refused('read_file', path=ident)
    assert 'second' in box.run('read_output', id=re.search(r"read_output\(id='(T\d+)'\)", text).group(1))


def test_notes_and_finish_with_other_words(box):
    assert 'saved' in box.run('notes_write', content='# Goal') and box.ctx.notepad.text == '# Goal'
    text = box.refused('finish', summary='x', result='done')
    assert 'result (one of changed, no_change_needed, open)' in text


def test_no_blockers_in_words_are_no_blockers(box):
    for nothing in ('none', ['none'], ['None.'], 'keine', ['-'], ['No blockers']):
        args = box.registry.parse('finish', json.dumps({'summary': 'x', 'result': 'changed', 'blockers': nothing, 'hints': nothing}))[1]
        assert args['blockers'] == [] and args['hints'] == []
    for real in (['none of the mails can be sent'], ['none', 'the key is missing']):
        assert box.registry.parse('finish', json.dumps({'summary': 'x', 'result': 'open', 'blockers': real}))[1]['blockers'] == real


def test_the_result_of_finish_in_other_words(box):
    for word, value in (('No change needed', 'no_change_needed'), ('unchanged', 'no_change_needed'), (['open'], 'open'),
                        ('Not needed', 'no_change_needed'), ('not finished', 'open'),
                        ('geändert', 'changed'), ('keine_aenderung_noetig', 'no_change_needed'), ('offen', 'open')):  # before 0.6
        assert box.registry.parse('finish', json.dumps({'summary': 'x', 'result': word}))[1]['result'] == value


def test_one_refusal_names_every_mistake_of_the_call(box):
    text = box.refused('finish', evidence='x', result='done', changed_files="['a.py']")
    for part in ('unknown parameters evidence', 'required parameter missing: summary (text)',
                 'result (one of changed, no_change_needed, open)', 'changed_files got', '["a.py", "b.py"]'):
        assert part in text


# ---- commands ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize('command', ['read -p "Continue? " x; echo "got $x"', 'cat', 'python3 -c "input()"', 'git log', 'less app/orders.py'])
def test_a_command_that_wants_a_terminal_ends_at_once(box, command):
    start = time.monotonic()
    assert box.run('shell', command=command).startswith('exit ')
    assert time.monotonic() - start < 20


def test_an_editor_is_refused_with_the_tools_that_edit(box):
    for command in ('vi app/orders.py', 'cd app && vim orders.py'):
        text = box.refused('shell', command=command)
        assert 'nothing run' in text and 'edit_file' in text
    assert box.run('shell', command='echo vi').startswith('exit 0')


def test_terminal_output_is_readable(box):
    answer = box.run('shell', command=r'printf "\033[32m10%%\033[0m\r20%%\r100%%\ndone\n"; printf "\033[31merr\033[0m\n" >&2')
    assert '\x1b' not in answer and '100%\ndone' in answer and '20%' not in answer and 'err' in answer


def test_a_bare_cd_says_that_the_next_command_starts_in_the_repository(box):
    assert 'cd dir && command' in box.run('shell', command='cd app')
    assert 'orders.py' in box.run('shell', command='cd app && ls')


# ---- tests ---------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize('select, passed', [
    ('tests/test_orders.py', 2), ('tests/test_orders.py::test_empty', 1), (['tests/test_orders.py::test_empty', 'tests/test_orders.py::TestTax'], 2),
    ('test_empty', 1)])
def test_selected_tests_run(box, select, passed):
    answer = box.run('run_tests', select=select)
    assert answer.startswith('Tests green') and f'{passed} passed' in answer


@pytest.mark.parametrize('select', ['tests.test_orders.TestTax', 'tests/test_order.py', 'test/test_orders.py'])
def test_a_selection_that_does_not_exist_is_no_red_run_and_the_named_one_works(box, select):
    text = box.refused('run_tests', select=select)
    assert not box.ctx.facts.tests
    assert box.run('run_tests', select=re.search(r"select='([^']+)'", text).group(1)).startswith('Tests green')


@pytest.mark.parametrize('name, args', [
    ('run_tests', {'args': '--nope'}), ('run_tests', {'select': 'tests/test_orders.py::test_nope'}),
    ('run_tests', {'command': f'{PYTEST} -q tests/gone.py'}), ('run_tests', {'args': "-m 'not ('"}),
    ('shell', {'command': f'{PYTEST} -q --nope'}), ('shell', {'command': f'{PYTEST} -q tests/gone.py | tail -3'})])
def test_a_call_pytest_refuses_is_no_test_run(box, name, args):
    answer = box.run(name, **args)
    assert 'o test ran: pytest refused the call' in answer and 'Tests red' not in answer, answer
    assert not box.ctx.facts.tests


def test_a_broken_conftest_is_a_red_run_and_finding_no_test_is_not(box):
    """The first ends with exit 4 like a wrong call, but the project is broken; the second fails nothing."""
    assert box.run('run_tests', select='nothing_of_this_name').startswith('Tests result unverified')
    (box.repo / 'conftest.py').write_text('import no_such_module\n')
    assert box.run('run_tests').startswith('Tests red (exit 4') and box.ctx.facts.tests[-1].state == 'rot'


@pytest.mark.parametrize('at_start, blocking', [(2, True), (0, False)])
def test_tests_that_are_gone_stay_open_in_the_final_check(box, at_start, blocking):
    box.ctx.facts.tests_at_start = at_start
    (box.repo / 'tests' / 'test_orders.py').write_text('')
    box.run('run_tests')
    found = [f for f in run_checks(box.ctx.ws, box.ctx.facts, None, f'{PYTEST} -q', {}) if f.code == 'K5']
    assert len(found) == 1 and found[0].blocking is blocking and 'exit 5' in found[0].text


def test_a_second_quiet_option_keeps_the_counts(box):
    for args in ('-q', '-x -q', ['-q', '-x']):
        assert '2 passed' in box.run('run_tests', args=args)


# ---- background processes ---------------------------------------------------------------------------------------------------
SERVER = '''import http.server, sys
print("\\x1b[32mstarting\\x1b[0m", flush=True)
httpd = http.server.HTTPServer(("127.0.0.1", 0 if len(sys.argv) < 2 else int(sys.argv[1])), http.server.SimpleHTTPRequestHandler)
print("Listening on (http://localhost:%s)" % httpd.server_port, flush=True)
httpd.serve_forever()
'''


def test_waiting_for_text_that_is_no_regular_expression_or_for_an_address(box):
    box.put('serve.py', SERVER.encode())
    answer = box.run('proc_start', command=[sys.executable, 'serve.py'], wait_for='Listening on (', timeout_s=20)
    assert 'P1 started' in answer and '\nstarting\n' in answer and 'timeout' not in answer
    port = re.search(r'localhost:(\d+)', answer).group(1)
    assert 'Listening' in box.run('proc_logs', id='1') and 'Listening' in box.run('proc_logs', id='p1', wait_for=f'http://localhost:{port}/')
    taken = box.run('proc_start', command=f'{sys.executable} serve.py {port}', wait_for=f'port {port}', timeout_s=20)
    assert 'Address already in use' in taken  # the error of the new process, not the old one's open port
    assert 'P1 (running' in box.refused('proc_logs', id='P7')
    assert 'P1 exited' in box.run('proc_stop', id=1)
    assert box.run('proc_logs', id='P1').startswith('P1 exited')


def test_a_process_that_ended_is_not_offered_for_more(box):
    answer = box.run('proc_start', command=f'{sys.executable} nothere.py', wait_for='ready', timeout_s=20)
    assert 'exit 2' in answer and "can't open file" in answer and 'Continue with' not in answer


# ---- one whole session ---------------------------------------------------------------------------------------------------------
def test_a_session_with_typical_slips_ends_with_the_right_files(repo, cfg):
    from kiste_code.agent import Agent
    from kiste_code.model import ScriptedModel
    agent = Agent(cfg, ScriptedModel([
        step(call('read_file', file_path=str(repo / 'calc.py'))),
        step(call('edit_file', path='src/calc.py', old_string='return a - b', new_string='return a + b')),
        step(call('edit_file', path='calc.py', old_string='    1| def add(a, b):\n    2|     return a - b',
                  new_string='    1| def add(a, b):\n    2|     return a + b')),
        step(call('apply_patch', patch='*** Begin Patch\n*** Update File: calc.py\n@@ def mul(a, b):\n-    return a * b\n'
                                       '+    return b * a\n*** End Patch')),
        step(call('run_tests', args='-q')),
        step(call('finish', summary='add fixed, tests green', result='changed', changed_files=['calc.py'],
                  blockers='none'))]), repo)
    result = agent.run('add subtracts')
    answers = [m['content'] for m in agent.messages if m['role'] == 'tool']
    assert "path='calc.py'" in answers[1] and 'line number prefixes removed' in answers[2] and '2 passed' in answers[4]
    assert (repo / 'calc.py').read_text() == textwrap.dedent('''\
        def add(a, b):
            return a + b


        def mul(a, b):
            return b * a
        ''')
    assert result.status == 'completed'
