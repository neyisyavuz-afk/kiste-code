#!/bin/bash
# Builds the three smoke repos under $1 (default ./repos).
set -e
R=${1:-./repos}; rm -rf "$R"; mkdir -p "$R"
init() { git -C "$1" init -q && git -C "$1" add -A && git -C "$1" -c user.name=t -c user.email=t@example.invalid commit -qm start; }

# 1) hanging test: the program reads all of stdin before it answers, the test waits for the first line
mkdir -p "$R/hang/greet" "$R/hang/tests"
cat > "$R/hang/greet/__init__.py" <<'PY'
PY
cat > "$R/hang/greet/__main__.py" <<'PY'
import sys


def main():
    names = sys.stdin.read().splitlines()
    for name in names:
        print(f'Hello, {name}!')


main()
PY
cat > "$R/hang/tests/test_greet.py" <<'PY'
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_answers_each_line_right_away():
    p = subprocess.Popen([sys.executable, '-m', 'greet'], cwd=ROOT, text=True,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    p.stdin.write('Ada\n')
    p.stdin.flush()
    assert p.stdout.readline() == 'Hello, Ada!\n'
    p.stdin.close()
    assert p.wait() == 0
PY
init "$R/hang"

# 2) + 3) notes turn: a task that reads a dozen modules, run in a small window so the context is compacted
mkdir -p "$R/notes/inventory" "$R/notes/tests"
python3 - "$R/notes" <<'PY'
import sys, textwrap
root = sys.argv[1]
kinds = ['pallet', 'crate', 'drum', 'bag', 'box', 'roll', 'coil', 'tank', 'sack', 'tray', 'bin', 'case']
for i, k in enumerate(kinds):
    funcs = []
    for j in range(8):
        funcs.append(textwrap.dedent(f'''
        def {k}_rule_{j}(qty, weight_kg):
            """Handling rule {j} for a {k}: returns the number of handling units."""
            if qty <= 0:
                raise ValueError('qty must be positive')
            per_unit = {j + 2 + i}
            units = -(-qty // per_unit)
            if weight_kg * qty > {500 + 50 * j}:
                units += {1 + j % 3}
            return units
        '''))
    open(f'{root}/inventory/{k}.py', 'w').write('"""Handling rules for {}s."""\n'.format(k) + ''.join(funcs))
open(f'{root}/inventory/__init__.py', 'w').write('')
open(f'{root}/tests/test_smoke.py', 'w').write('from inventory import pallet\n\n\ndef test_pallet():\n    assert pallet.pallet_rule_0(4, 1) == 2\n')
open(f'{root}/conftest.py', 'w').write('')
PY
init "$R/notes"
