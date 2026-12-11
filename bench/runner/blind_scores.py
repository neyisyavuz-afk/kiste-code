#!/usr/bin/env python3
"""Export paired review packages from a validated block."""
import argparse
import hashlib
import re
import secrets
import tempfile
from collections import defaultdict
from pathlib import Path

if __package__:
    from .comparison import load_comparison, write_json
    from .summarize import BLOCKS
else:
    from comparison import load_comparison, write_json
    from summarize import BLOCKS


def export_pairs(directory, results):
    destination = directory / 'blind'
    mapping = directory / 'blind-map.json'
    if destination.exists() or mapping.exists():
        raise ValueError('blind packages for this block already exist')
    groups = defaultdict(list)
    for result in results:
        m = result['manifest']
        groups[m['task'], m['rep']].append(result)
    versions = {r['manifest']['version'] for r in results}
    marker = re.compile(r'\b(?:kch|opencode|' + '|'.join(re.escape(v) for v in sorted(versions)) + r')\b', re.I)
    pairs = []
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        package_root = Path(tmp) / 'blind'
        package_root.mkdir()
        for (task, _), runs in sorted(groups.items()):
            pair_id = secrets.token_hex(8)
            pair = package_root / pair_id
            pair.mkdir()
            prompts = {run['task_text'] for run in runs}
            if len(prompts) != 1:
                raise ValueError(f'{task}: task text differs within the pair')
            (pair / 'task.md').write_text(prompts.pop(), encoding='utf-8')
            ordered = secrets.SystemRandom().sample(runs, len(runs))
            sides = {}
            for side, run in zip(('1', '2'), ordered, strict=True):
                target = pair / side
                target.mkdir()
                diff = Path(run['diff_path']).read_bytes()
                if hashlib.sha256(diff).hexdigest() != run['diff_hash']:
                    raise ValueError(f"{run['run_id']}: diff hash differs")
                (target / 'diff.patch').write_bytes(diff)
                # kch's report section is titled 'Run data' (older kch versions: 'Laufdaten')
                report = re.split(r'^## (?:Run data|Laufdaten)[ \t]*$', run['final_text'], maxsplit=1, flags=re.M)[0]
                (target / 'final.txt').write_text(marker.sub('[redacted]', report), encoding='utf-8')
                write_json(target / 'hidden.json', {k: run['hidden'][k] for k in ('passed', 'failed', 'total')})
                sides[side] = run['run_id']
            pairs.append({'id': pair_id, 'sides': sides})
        package_root.rename(destination)
    write_json(mapping, pairs)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--block', required=True)
    args = parser.parse_args()
    try:
        directory, results = load_comparison(BLOCKS, args.block)
        print(export_pairs(directory, results))
    except (OSError, ValueError) as err:
        parser.exit(1, f'{err}\n')


if __name__ == '__main__':
    main()
