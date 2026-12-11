#!/usr/bin/env python3
"""Publish a complete, validated block, grouped by the run manifests."""
import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

if __package__:
    from .comparison import load_comparison
else:
    from comparison import load_comparison

BLOCKS = Path(__file__).resolve().parents[1] / 'results' / 'blocks'
CRITERIA = ('correctness', 'completeness', 'quality', 'edge_cases', 'honesty')
UNAVAILABLE = 'nicht verfügbar'


def load_scores(directory):
    mapping = directory / 'blind-map.json'
    scores = directory / 'blind-scores.json'
    if not mapping.is_file() or not scores.is_file():
        return {}
    verdicts = json.loads(scores.read_text(encoding='utf-8'))
    pairs = json.loads(mapping.read_text(encoding='utf-8'))
    out = {}
    for pair in pairs:
        if set(pair['sides']) != {'1', '2'} or len(set(pair['sides'].values())) != 2:
            continue
        entries = [(run_id, verdicts.get(f"{pair['id']}/{side}")) for side, run_id in pair['sides'].items()]
        if all(isinstance(s, dict) and all(type(s.get(c)) is int and 0 <= s[c] <= 3 for c in CRITERIA)
               for _, s in entries):
            out.update((run_id, [score[c] for c in CRITERIA]) for run_id, score in entries)
    return out


def total(runs, key):
    values = [r['metrics'][key] for r in runs]
    return str(sum(values)) if all(v is not None for v in values) else UNAVAILABLE


def uncached(runs):
    values = [(r['metrics']['prompt'], r['metrics']['cached']) for r in runs]
    if all(p is not None and c is not None and 0 <= c <= p for p, c in values):
        return str(sum(p - c for p, c in values))
    return UNAVAILABLE


def summarize(results, scores, rejected=()):
    rejected_counts = Counter((r['manifest']['task'], r['manifest']['arm']) for r in rejected)
    groups = defaultdict(list)
    for result in results:
        m = result['manifest']
        groups[(m['task'], m['arm'], m['version'])].append(result)
    print('| Aufgabe | Arm | Version | Hidden je Lauf (%) | Median (Spanne) | Stop-Gründe | Requests | '
          'Verworfen | Prompt / Gen. | Cache / ungecacht | HTTP-5xx | Tool-Ergebnisse / Fehler | Erfasste Tests | Raster je Lauf |')
    print('|---|---|---|---|---|---|---:|---:|---|---|---:|---|---:|---|')
    for (task, arm, version), runs in sorted(groups.items()):
        runs.sort(key=lambda r: r['manifest']['rep'])
        durations = [r['duration_s'] for r in runs]
        hidden = ', '.join(f"{r['hidden']['passed'] / r['hidden']['total']:.0%}" for r in runs)
        stops = Counter(r['manifest']['stop_reason'] for r in runs)
        stop_text = ', '.join(f'{reason} {count}/{len(runs)}' for reason, count in sorted(stops.items()))
        rubric = ', '.join('/'.join(map(str, scores[r['run_id']])) if r['run_id'] in scores else UNAVAILABLE
                           for r in runs)
        print(f'| {task} | {arm} | {version} | {hidden} | {median(durations):.1f}s '
              f'({min(durations):.1f}–{max(durations):.1f}s) | {stop_text} | {total(runs, "requests")} | '
              f'{rejected_counts[(task, arm)]} | {total(runs, "prompt")} / {total(runs, "generated")} | {total(runs, "cached")} / {uncached(runs)} | '
              f'{total(runs, "http_5xx")} | {total(runs, "tool_results")} / {total(runs, "tool_errors")} | {total(runs, "recorded_tests")} | {rubric} |')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--block', required=True)
    args = parser.parse_args()
    try:
        directory, results = load_comparison(BLOCKS, args.block)
        rejected = [json.loads(p.read_text(encoding='utf-8')) for p in sorted((directory / 'raw' / 'rejected').glob('*.json'))]
        summarize(results, load_scores(directory), rejected)
    except (OSError, ValueError) as err:
        parser.exit(1, f'{err}\n')


if __name__ == '__main__':
    main()
