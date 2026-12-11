"""Generate synthetic JSONL event files for manual benchmarks.

Example:

    python tools/generate_events.py --count 100000 --users 6000 \
        --out /tmp/events-100k.jsonl
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

ACTIONS = [
    "login",
    "logout",
    "view",
    "search",
    "export",
    "import",
    "update",
    "delete",
    "share",
    "comment",
    "upload",
    "download",
]


def generate(count: int, users: int, out: Path, seed: int, malformed: int) -> None:
    if count < 0 or users < 1:
        raise SystemExit("count must be >= 0 and users must be >= 1")

    rng = random.Random(seed)
    out.parent.mkdir(parents=True, exist_ok=True)

    with out.open("w", encoding="utf-8", newline="\n") as handle:
        for index in range(count):
            if index % 7 == 0:
                user = f"user-{rng.randrange(0, max(1, users // 4)):04d}"
            else:
                user = f"user-{rng.randrange(0, users):04d}"
            event = {
                "event_id": f"evt-{index:09d}",
                "ts": f"2026-01-{(index % 28) + 1:02d}T12:00:00Z",
                "user": user,
                "action": ACTIONS[rng.randrange(0, len(ACTIONS))],
                "duration_ms": rng.randrange(1, 900),
            }
            handle.write(json.dumps(event, separators=(",", ":")) + "\n")

        for index in range(malformed):
            handle.write(f"not-json line {index}\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=100000)
    parser.add_argument("--users", type=int, default=6000)
    parser.add_argument("--malformed", type=int, default=0)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    generate(args.count, args.users, args.out, args.seed, args.malformed)
    print(f"wrote {args.count} events to {args.out}")


if __name__ == "__main__":
    main()
