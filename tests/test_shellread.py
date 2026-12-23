"""The reader of shell commands: the same commands as bash sees, however they are spelled. Nothing is run here."""
import random
import re
import shlex
import shutil
import subprocess
import time

import pytest

from kiste_code.permissions import escalates, executed_text, is_readonly
from kiste_code.sandbox import risky_findings
from kiste_code.shellread import every, read


def commands(text):
    script = read(text)
    assert not script.unclear, script.unclear
    return [' '.join(w or "''" for w in c.words) for c in every(script)]


@pytest.mark.parametrize('text, expected', [
    # lines that a backslash joins: also in a word, an operator, before a comment – not in '…', in a comment, after "\\"
    ('git \\\npush', ['git push']), ('git pu\\\nsh', ['git push']), ('a &\\\n& b', ['a', 'b']), ('a $\\\n(b)', ['b', 'a $\\\n(b)']),
    ('a \\\n# b; c', ['a']), ('a\\\n# b', ['a# b']), ('a # b \\\nc', ['a', 'c']), ("a 'b\\\nc'", ['a b\\\nc']), ('a "b\\\nc"', ['a bc']),
    ('a \\\\\nb', ['a \\', 'b']),
    # quotes
    ("a 'b c' \"d 'e\" f\\ g", ["a b c d 'e f g"]), ("a $'b\\'c' ; d ; e 'f'", ["a b'c", 'd', 'e f']), ("a $'\\x41\\102\\t' $\"b c\"", ['a AB\t b c']),
    ("read -d $'\\0' f", ["read -d '' f"]), ('a "\\$b" "\\d"', ['a $b \\d']), ("a '#' b#c \\#d", ['a # b#c #d']),
    # comments
    ("a # don't\nb # it's", ['a', 'b']), ('a;#b\nc', ['a', 'c']),
    # heredocs
    ("a '<<E'\nb\nE", ['a <<E', 'b', 'E']), ('a # <<E\nb\nE', ['a', 'b', 'E']), ('a <<E; b\nc\nE\nd', ['a', 'b', 'd']), ("a <<'E' <<-F\n$(b)\nE\n\t$(c)\n\tF\nd", ['c', 'a', 'd']),
    ('a <<E\nb\\\nE\nE\nc', ['a', 'c']), ("a <<\\E\nb\\\nE\nc", ['a', 'c']), ('a $((1<<2))\nb\n2', ['a $((1<<2))', 'b', '2']), ('a <<<E\nb\nE', ['a', 'b', 'E']),
    # commands in words
    ('a "$(b "c d")" `e \\`f\\``', ['b c d', 'f', 'e `f`', 'a $(b "c d") `e \\`f\\``']), ('a <(b) >(c)', ['b', 'c', 'a <(b) >(c)']), ('a "${ b; }" ${| c; }', ['b', 'c', 'a ${ b; } ${| c; }']),
    ('a ${b:-$(c)}', ['c', 'a ${b:-$(c)}']), ('a=(b $(c)); d', ['c', 'a=(b $(c))', 'd']), ("a \"$(b <<'E'\n)'\nE\n)\"", ['b', "a $(b <<'E'\n)'\nE\n)"]), ('$((a); (b))', ['a', 'b', '$((a); (b))']),
    # blocks
    ('if a; then b; else c; fi > d', ['a', 'b', 'c', '']), ('while a; do b; done | c', ['a', 'b', 'c']), ('for a in b c; do d; done', ['for a in b c', 'd']), ('for a do b; done', ['for a', 'b']),
    ('for ((a=0; a<3; a++)); do b; done', ['for a=0; a<3; a++', 'b']), ('case a in b) c;; (d|e) f;; esac; g', ['case a b d e', 'c', 'f', 'g']), ('(a; b) && { c; }', ['a', 'b', 'c']),
    ('a() { b; }; function c { d; }', ['b', 'd']), ('[[ $a =~ ^(b|c)$ && d < e ]] && f', ['[[ $a =~ ^ b c $ d e ]]', 'f']), ('! time -p a', ['a']),
    # texts a shell runs
    ("bash -c 'a; b' c", ['bash -c a; b c', 'a', 'b']), ('timeout 5 sh -xc a', ['timeout 5 sh -xc a', 'a']), ("eval 'a;' b", ['eval a; b', 'a', 'b']), ("bash <<'E'\na\nE", ['bash', 'a']),
    ("cat <<'E' | sh\na\nE", ['cat', 'a', 'sh']), ("find . -exec sh -c 'a {}' \\;", ['find . -exec sh -c a {} ;', 'a {}']),
    ("{ cat <<'E'\na; b\nE\n} | tee c | sh", ['cat', 'a', 'b', 'tee c', 'sh']), ("x=$(cat <<'E'\na\nE\n)\neval \"$x\"", ['cat', 'a', "x=$(cat <<'E'\na\nE\n)", 'eval $x', '$x'])])
def test_a_command_is_split_like_in_bash(text, expected):
    assert commands(text) == expected


@pytest.mark.parametrize('text', [
    "a 'b", 'a "b', 'a $(b', 'a `b', 'a )', '(a', 'a ${b', "a $'b", 'a !(b)', 'case a in b', 'a <<$b\nc\n$b', 'a <<E $(b\n)\nc\nE', 'a "${b#\'$c\'}"', 'a $[1+1]', 'a[1 + 2]=b',
    'a <', 'a ;; b', "bash -c 'a \"b'", '$(' * 50 + ')' * 50])
def test_what_is_not_sure_never_counts_as_reading_and_asks(text):
    assert read(text).unclear and not is_readonly(text)
    assert any('cannot tell for sure' in f.reason for f in risky_findings(f'{text}'))
    assert read(f'ls; {text}').unclear and escalates(f'{text} ; sudo b')  # what stands around it is still looked at


# ---- the same command in random spellings ------------------------------------------------------------------------
_PIECES = ['a', 'b c', '#', "'", '"', '\\', '$x', '`', ';', '|', '<<E', '(', ')', '&&', '-o', 'E', '{', '*', '\n']


def spelled(r, value):
    """One of the many ways to write a word with this value."""
    out, i = '', 0
    while i < len(value):
        part = value[i:i + r.randint(1, 4)]
        i += len(part)
        kind = r.randrange(5)
        if kind == 0 and "'" not in part:
            out += f"'{part}'"
        elif kind == 1:
            out += '"' + ''.join('\\' + c if c in '"\\$`' else c + r.choice(['', '', '\\\n']) for c in part) + '"'
        elif kind == 2:
            out += "$'" + ''.join({'\n': '\\n'}.get(c, '\\' + c if c in "'\\" else r.choice([c, f'\\x{ord(c):02x}'])) for c in part) + "'"
        else:
            out += ''.join(c + r.choice(['', '', '\\\n']) if c.isalnum() or c == '-' else "'\n'" if c == '\n' else '\\' + c for c in part)
    return out


def script(r):
    """(the text, the words of its commands)"""
    text, words, waiting = '', [], []
    for _ in range(r.randint(1, 4)):
        values = ['p'] + [''.join(r.choice(_PIECES) for _ in range(r.randint(1, 3))) for _ in range(r.randint(0, 3))]
        words.append(values)
        text += r.choice([' \\\n ', '  ', '\t', ' \\\n']).join(spelled(r, v) for v in values)
        if r.random() < .3:
            text, waiting = text + r.choice([" <<'E'", ' <<\\E', ' <<-"E"']), [*waiting, "it's; $(a `\n# \"\n"]
        text += r.choice(['; ', ' &&\\\n ', ' |\n' if not waiting else ' | ', " # don't; ( \\\n", '\n', ' &\\\n& '])
        if text.endswith('\n') and not text.endswith('\\\n ') and waiting:
            text, waiting = text + ''.join(body + 'E\n' for body in waiting), []
    return text + 'p\n' + ''.join(body + 'E\n' for body in waiting), [*words, ['p']]


def test_random_spellings_are_read_like_bash_reads_them(tmp_path):
    bash = [shutil.which('bash'), '--pretty-print']
    bash_prints = subprocess.run([*bash, '/dev/null'], capture_output=True).returncode == 0
    for seed in range(300):
        text, words = script(random.Random(seed))
        assert not read(text).unclear, (seed, text)
        assert [c.words for c in read(text).commands] == words, (seed, text)
        if bash_prints and seed < 60:  # bash parses and prints the text, it runs nothing
            (tmp_path / 'text').write_text(text)
            out = subprocess.run([*bash, tmp_path / 'text'], capture_output=True, text=True, env={'PATH': ''})
            assert out.returncode == 0 and not out.stderr, (seed, text, out.stderr)
            if '<<' not in out.stdout:
                printed, known = ([x for w in ws if (x := re.sub(r'\\(?=[`$])|;+$', '', w)) not in ('', '|', '&&')]  # what shlex reads
                                  for ws in (shlex.split(out.stdout), [w for c in words for w in c]))  # differently or as a word
                assert printed == known, (seed, text)


def test_long_texts_are_read_in_a_moment():
    before = time.process_time()
    for form in ('bash -c "ls; $({})"', "bash -c \"$(cat <<'E{n}'\n{}\nE{n}\n)\"", "{{ cat <<'E{n}'\n{}\nE{n}\n}} | bash"):
        text = 'git push'
        for n in range(18):  # each level once, not twice as often as the one around it
            text = form.format(text, n=n + 10)
        assert 'git push' in [f.reason[:8] for f in risky_findings(text)]
    for piece in ('<', '(', '$(', '`', '"', '\\\n', '$((', '${x', '{ ', 'a;', 'a|', '<<E\n', '$x', '[[ ', ' ', 'a=(', "$'a' ", 'x=$(mktemp);', 'xargs '):
        text = piece * (20000 // len(piece))
        risky_findings(text)
        is_readonly(text)
    assert time.process_time() - before < 20


def test_the_searched_text_has_the_commands_without_what_only_looks_like_one():
    assert executed_text("git -C 'a; b' \\\n push # sudo x") == 'git -C a__b push\n"a; b"'
    assert executed_text("grep 'git push' a | wc -l; echo \"sudo $(date)\"") == 'grep _ _ | wc -l ; echo _\ndate'
    assert 'git push' in executed_text('ssh host "git push"') and 'git push' in executed_text("python3 - <<'E'\ngit push\nE")
