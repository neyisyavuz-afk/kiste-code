"""Aggregation of JSONL event logs."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Report:
    """Aggregated view of one or more event files."""

    total_events: int
    malformed: int
    duplicates: int
    top_users: list[tuple[str, int]]
    top_actions: list[tuple[str, int]]


def aggregate_files(paths: list[str | Path], top: int = 10) -> Report:
    """Aggregate several JSONL shards in order, deduplicating event IDs."""

    if top < 1:
        raise ValueError("top must be at least 1")

    events: list[tuple[str, str]] = []
    seen_ids: set[str] = set()
    malformed = 0
    duplicates = 0

    for raw_path in paths:
        with open(raw_path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    malformed += 1
                    continue
                if not isinstance(payload, dict):
                    malformed += 1
                    continue

                event_id = payload.get("event_id")
                user = payload.get("user")
                action = payload.get("action")
                if not isinstance(event_id, str) or not event_id.strip():
                    malformed += 1
                    continue
                if not isinstance(user, str) or not user.strip():
                    malformed += 1
                    continue
                if not isinstance(action, str) or not action.strip():
                    malformed += 1
                    continue

                event_id = event_id.strip()
                if event_id in seen_ids:
                    duplicates += 1
                    continue
                seen_ids.add(event_id)
                events.append((user.strip(), action.strip()))

    users: list[str] = []
    for user, _action in events:
        if user not in users:
            users.append(user)
    users.sort()

    user_counts: list[tuple[str, int]] = []
    for user in users:
        count = 0
        for candidate, _action in events:
            if candidate == user:
                count += 1
        user_counts.append((user, count))
    user_counts.sort(key=lambda item: (-item[1], item[0]))

    actions: list[str] = []
    for _user, action in events:
        if action not in actions:
            actions.append(action)
    actions.sort()

    action_counts: list[tuple[str, int]] = []
    for action in actions:
        count = 0
        for _user, candidate in events:
            if candidate == action:
                count += 1
        action_counts.append((action, count))
    action_counts.sort(key=lambda item: (-item[1], item[0]))

    return Report(
        total_events=len(events),
        malformed=malformed,
        duplicates=duplicates,
        top_users=user_counts[:top],
        top_actions=action_counts[:top],
    )


def aggregate_file(path: str | Path, top: int = 10) -> Report:
    """Convenience wrapper for a single file."""

    return aggregate_files([path], top=top)
